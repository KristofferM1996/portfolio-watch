"""One complete run: check, save, decide, deliver."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .atlassian import AtlassianError
from .checks import build_checks, run_checks
from .config import Config
from .confluence import Confluence, PageProblem, publish_runbooks, publish_status
from .http import Transport
from .incidents import apply_results
from .jira import Jira, deliver
from .render import status_section
from .store import Store

STATE_WARNING = 300_000  # bytes. DynamoDB stops at 400 KB


@dataclass
class Links:
    """How to turn ids into addresses. The site address is private, so it comes from outside."""

    issue: Callable[[str], str]
    page: Callable[[str], str]


@dataclass
class Summary:
    started: bool = True
    results: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def run_once(
    config: Config,
    http: Transport,
    store: Store,
    jira: Jira,
    confluence: Confluence,
    links: Links,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None] = time.sleep,
    github_token: str | None = None,
    demo: bool = False,
) -> Summary:
    now = clock()
    if not store.acquire_lock(now):
        return Summary(started=False, problems=["Another run is in progress"])
    try:
        state = store.load_state()
        if state.get("last_run_id") is None:
            # A new or lost state. What was saved before this is history, not something to report.
            state["last_run_id"] = _newest_id(store)
            store.save_state(state)
        checks = build_checks(config, http, github_token, now)
        results = [r.as_dict() for r in run_checks(checks, config.retry_delays_seconds, sleep)]

        # Save before talking to Jira or Confluence, so an outage there never loses a result.
        run = {
            "run_id": f"{now:%Y%m%dT%H%M%S%fZ}",
            "started_at": now.isoformat(),
            "results": results,
        }
        store.save_run(run | ({"demo": True} if demo else {}))
        runs = store.load_runs()
        # Also what was saved right before a crash, and never looked at.
        missed = [r for r in runs if state["last_run_id"] < r["run_id"] < run["run_id"]]
        for saved in [*missed, run]:
            started = datetime.fromisoformat(saved["started_at"])
            apply_results(state, saved["results"], started, config.unknown_runs_before_issue)
            state["last_run_id"] = saved["run_id"]

        def checkpoint() -> None:
            store.save_state(state)

        checkpoint()
        for delay in (*config.delivery_retry_seconds, None):
            problems = _deliver(state, runs, jira, confluence, links, now, checkpoint, demo)
            if delay is None or not any(temporary for _, temporary in problems):
                break
            sleep(delay)
        problems = [text for text, _ in problems]
        size = len(json.dumps(state, ensure_ascii=False).encode())
        if size > STATE_WARNING:
            problems.append(f"The state is {size // 1000} KB, and there is only room for 400")
        state["last_completed_at"] = clock().isoformat()
        checkpoint()
        return Summary(results=results, problems=problems)
    finally:
        store.release_lock()


def _newest_id(store: Store) -> str:
    newest = store.load_runs(1)
    return newest[0]["run_id"] if newest else ""


def _deliver(state, runs, jira, confluence, links, now, checkpoint, demo) -> list[tuple[str, bool]]:
    """Returns what went wrong, and if it can be worth trying again in a moment."""
    problems = []
    try:
        publish_runbooks(confluence, state, links.page)
    except AtlassianError as error:
        problems.append((str(error), error.temporary))
    problems += deliver(jira, state, now, checkpoint)
    try:
        section = status_section(state, runs, links.issue, demo)
        publish_status(confluence, state, section, f"{now:%Y-%m-%d}", checkpoint)
    except AtlassianError as error:
        problems.append((str(error), error.temporary))
    except PageProblem as error:
        problems.append((str(error), False))
    return problems


def is_stale(state: dict, now: datetime, max_age: timedelta) -> bool:
    """True if no run has completed recently, which means that the monitoring has stopped."""
    last = state["last_completed_at"]
    return last is None or now - datetime.fromisoformat(last) > max_age
