"""Checks one page or one workflow and answers ok, fail or unknown.

fail    = we got a clear answer, and the project is broken
unknown = the check itself failed, so we cannot say anything about the project
"""

import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from .config import Config, Page, Project
from .http import NetworkError, Transport

OK, FAIL, UNKNOWN = "ok", "fail", "unknown"

GREEN = {"success", "neutral"}
RED = {"failure", "timed_out", "startup_failure"}
# Some servers answer an unknown address with the front page and 200. A script never starts so.
HTML = re.compile(rb"(?:\xef\xbb\xbf)?\s*<(?:!doctype|html|head|body)\b", re.I)

LOADS = {"stylesheet", "modulepreload"}


class Assets(HTMLParser):
    """Finds the scripts and stylesheets that a browser would load. Comments do not count."""

    def __init__(self, address: str):
        super().__init__()
        self._base = address
        self.found: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "base" and values.get("href"):
            self._base = urljoin(self._base, values["href"])
        elif tag == "script" and values.get("src"):
            self.found.add(urljoin(self._base, values["src"].strip()))
        elif tag == "link" and values.get("href") and LOADS & set(values.get("rel", "").split()):
            self.found.add(urljoin(self._base, values["href"].strip()))


def own_assets(address: str, html: str) -> list[str]:
    """Only files from the same site. Another site being down is not this project's fault."""
    parser = Assets(address)
    parser.feed(html)
    return sorted(a for a in parser.found if urlsplit(a).netloc == urlsplit(address).netloc)


@dataclass(frozen=True)
class Result:
    check_id: str
    project: str
    url: str
    status: str
    kind: str = ""
    detail: str = ""
    attempts: int = 1
    first_problem: str = ""  # why the first attempt failed, when a later one was needed
    tested_at: str = ""  # when the newest test run that counts was finished
    retry: bool = True

    def as_dict(self) -> dict:
        data = asdict(self)
        del data["retry"]
        return data


@dataclass(frozen=True)
class Check:
    id: str
    project: str
    url: str
    run: Callable[[], Result]


def _page_check(http: Transport, config: Config, project: Project, page: Page) -> Check:
    check_id = f"{project.name}/page/{page.id}"

    def result(status: str, kind: str = "", detail: str = "") -> Result:
        return Result(check_id, project.name, page.url, status, kind, detail)

    def no_answer(error: NetworkError) -> Result:
        # Is it the page, or our own connection? Ask unrelated sites.
        for control in config.control_urls:
            try:
                http("GET", control, {}, None)
            except NetworkError:
                continue
            return result(FAIL, "page_unreachable", f"No answer ({error})")
        return result(UNKNOWN, "no_network", "The control sites did not answer either")

    def run() -> Result:
        try:
            answer = http("GET", page.url, {}, None)
        except NetworkError as error:
            return no_answer(error)
        if answer.status == 429:
            return result(UNKNOWN, "rate_limited", "The site asked us to slow down")
        if answer.status != 200:
            return result(FAIL, "page_http_error", f"HTTP {answer.status}")
        if page.must_contain.casefold() not in answer.text.casefold():
            if answer.cut:
                return result(UNKNOWN, "too_large", "The page is larger than what is read")
            return result(
                FAIL, "page_content_missing", f"Expected text missing: {page.must_contain}"
            )
        if page.check_assets:
            own = own_assets(answer.url or page.url, answer.text)
            if not own:
                return result(
                    FAIL, "page_content_missing", "The page loads no script or stylesheet"
                )
            for asset in own:
                try:
                    file = http("GET", asset, {}, None)
                except NetworkError as error:
                    return no_answer(error)
                if file.status == 429:
                    return result(UNKNOWN, "rate_limited", "The site asked us to slow down")
                wrong = ""
                if file.status != 200:
                    wrong = f"returned HTTP {file.status}"
                elif not file.body.strip():
                    wrong = "is empty"
                elif HTML.match(file.body):
                    wrong = "is a web page, not a script or stylesheet"
                if wrong:
                    detail = f"{urlsplit(asset).path} {wrong}"
                    return result(FAIL, "page_content_missing", detail)
        return result(OK)

    return Check(check_id, project.name, page.url, run)


def _ci_check(
    http: Transport, config: Config, project: Project, token: str | None, now: datetime
) -> Check:
    check_id = f"{project.name}/tests"
    repo = f"{config.owner}/{project.name}"
    url = f"https://github.com/{repo}/actions/workflows/{project.workflow}"
    api = (
        f"https://api.github.com/repos/{repo}/actions/workflows/{quote(project.workflow)}/runs"
        f"?branch={quote(project.branch, safe='')}&status=completed&per_page=20"
    )
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def result(status: str, kind: str = "", detail: str = "", **extra) -> Result:
        return Result(check_id, project.name, url, status, kind, detail, **extra)

    def too_old(tested_at: str) -> bool:
        if not project.max_test_age_days or not tested_at:
            return False
        limit = timedelta(days=project.max_test_age_days)
        return now - datetime.fromisoformat(tested_at) > limit

    def run() -> Result:
        try:
            answer = http("GET", api, headers, None)
        except NetworkError as error:
            return result(UNKNOWN, "github_unavailable", f"No answer from GitHub ({error})")
        if answer.status == 404:
            return result(FAIL, "ci_missing", "Repository or workflow not found")
        if answer.status != 200:
            # Asking again after a refusal only uses up more of the hourly limit.
            retry = answer.status not in (401, 403, 429)
            detail = f"GitHub API: HTTP {answer.status}"
            return result(UNKNOWN, "github_unavailable", detail, retry=retry)
        try:
            found = json.loads(answer.body)["workflow_runs"]
        except (ValueError, KeyError, TypeError):
            return result(UNKNOWN, "github_unavailable", "GitHub sent an answer we cannot read")
        for item in found:
            # A fork's pull request can come from a branch that is also called main.
            if item["event"].startswith("pull_request"):
                continue
            tested_at = item.get("updated_at") or ""
            if item["conclusion"] in GREEN:
                if too_old(tested_at):
                    detail = f"Last green run {tested_at[:10]}, {item['html_url']}"
                    return result(FAIL, "ci_stale", detail, retry=False, tested_at=tested_at)
                return result(OK, tested_at=tested_at)
            if item["conclusion"] in RED:
                detail = f"Latest run: {item['conclusion']}, {item['html_url']}"
                return result(FAIL, "ci_red", detail, retry=False, tested_at=tested_at)
            # Cancelled and skipped runs say nothing about the tests. Look further back.
        return result(UNKNOWN, "no_ci_run", "No finished test run found", retry=False)

    return Check(check_id, project.name, url, run)


def build_checks(
    config: Config,
    http: Transport,
    github_token: str | None = None,
    now: datetime | None = None,
) -> list[Check]:
    now = now or datetime.now(UTC)
    checks = []
    for project in config.projects:
        checks += [_page_check(http, config, project, page) for page in project.pages]
        if project.workflow:
            checks.append(_ci_check(http, config, project, github_token, now))
    return checks


def _run_safely(check: Check) -> Result:
    try:
        return check.run()
    except Exception as error:  # a bug in one check must not hide the other results
        detail = f"The check crashed: {type(error).__name__}"
        return Result(
            check.id, check.project, check.url, UNKNOWN, "check_crashed", detail, retry=False
        )


def run_checks(
    checks: list[Check], delays: tuple[int, ...], sleep: Callable[[float], None] = time.sleep
) -> list[Result]:
    """Run everything, then wait and repeat only what was not ok. The last answer counts."""
    results: dict[str, Result] = {}
    todo = checks
    for attempt, delay in enumerate((0, *delays), start=1):
        if delay:
            sleep(delay)
        with ThreadPoolExecutor(max_workers=8) as pool:
            for result in pool.map(_run_safely, todo):
                before = results.get(result.check_id)
                first = (before.first_problem or before.detail) if before else ""
                results[result.check_id] = replace(result, attempts=attempt, first_problem=first)
        todo = [c for c in todo if results[c.id].status != OK and results[c.id].retry]
        if not todo:
            break
    return [results[check.id] for check in checks]
