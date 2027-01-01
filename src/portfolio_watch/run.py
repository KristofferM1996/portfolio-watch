"""One complete run: check, save, decide, deliver."""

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
        checks = build_checks(config, http, github_token)
        results = [r.as_dict() for r in run_checks(checks, config.retry_delays_seconds, sleep)]

        # Save before talking to Jira or Confluence, so an outage there never loses a result.
        run = {"run_id": f"{now:%Y%m%dT%H%M%SZ}", "started_at": now.isoformat(), "results": results}
        store.save_run(run | ({"demo": True} if demo else {}))
        state = store.load_state()
        apply_results(state, results, now, config.unknown_runs_before_issue)

        def checkpoint() -> None:
            store.save_state(state)

        checkpoint()
        problems = _deliver(state, store, jira, confluence, links, now, checkpoint, demo)
        state["last_completed_at"] = clock().isoformat()
        checkpoint()
        return Summary(results=results, problems=problems)
    finally:
        store.release_lock()


def _deliver(state, store, jira, confluence, links, now, checkpoint, demo) -> list[str]:
    problems = []
    try:
        publish_runbooks(confluence, state, links.page)
    except AtlassianError as error:
        problems.append(str(error))
    problems += deliver(jira, state, now, checkpoint)
    try:
        section = status_section(state, store.load_runs(), links.issue, demo)
        publish_status(confluence, state, section, f"{now:%Y-%m-%d}", checkpoint)
    except (AtlassianError, PageProblem) as error:
        problems.append(str(error))
    return problems


def is_stale(state: dict, now: datetime, max_age: timedelta) -> bool:
    """True if no run has completed recently, which means that the monitoring has stopped."""
    last = state["last_completed_at"]
    return last is None or now - datetime.fromisoformat(last) > max_age
