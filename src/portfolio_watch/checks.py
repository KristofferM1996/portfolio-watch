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
from html import unescape
from urllib.parse import urljoin, urlsplit

from .config import Config, Page, Project
from .http import NetworkError, Transport

OK, FAIL, UNKNOWN = "ok", "fail", "unknown"

GREEN = {"success", "neutral"}
RED = {"failure", "timed_out", "startup_failure"}
ASSET = re.compile(
    r"""<(?:script|link)\b[^>]*?\b(?:src|href)=["']([^"']+\.(?:js|css)(?:\?[^"']*)?)["']""", re.I
)


@dataclass(frozen=True)
class Result:
    check_id: str
    project: str
    url: str
    status: str
    kind: str = ""
    detail: str = ""
    attempts: int = 1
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
        if page.must_contain not in answer.text:
            return result(
                FAIL, "page_content_missing", f"Expected text missing: {page.must_contain}"
            )
        if page.check_assets:
            assets = {urljoin(page.url, unescape(path)) for path in ASSET.findall(answer.text)}
            own = sorted(a for a in assets if urlsplit(a).netloc == urlsplit(page.url).netloc)
            if not own:
                return result(
                    FAIL, "page_content_missing", "The page loads no script or stylesheet"
                )
            for asset in own:
                try:
                    status = http("GET", asset, {}, None).status
                except NetworkError as error:
                    return no_answer(error)
                if status == 429:
                    return result(UNKNOWN, "rate_limited", "The site asked us to slow down")
                if status != 200:
                    name = urlsplit(asset).path
                    return result(FAIL, "page_content_missing", f"{name} returned HTTP {status}")
        return result(OK)

    return Check(check_id, project.name, page.url, run)


def _ci_check(http: Transport, config: Config, project: Project, token: str | None) -> Check:
    check_id = f"{project.name}/tests"
    repo = f"{config.owner}/{project.name}"
    url = f"https://github.com/{repo}/actions/workflows/{project.workflow}"
    api = (
        f"https://api.github.com/repos/{repo}/actions/workflows/{project.workflow}/runs"
        f"?branch={project.branch}&status=completed&per_page=20"
    )
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def result(status: str, kind: str = "", detail: str = "", retry: bool = True) -> Result:
        return Result(check_id, project.name, url, status, kind, detail, retry=retry)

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
        for item in json.loads(answer.body)["workflow_runs"]:
            # A fork's pull request can come from a branch that is also called main.
            if item["event"].startswith("pull_request"):
                continue
            if item["conclusion"] in GREEN:
                return result(OK)
            if item["conclusion"] in RED:
                detail = f"Latest run: {item['conclusion']}, {item['html_url']}"
                return result(FAIL, "ci_red", detail, retry=False)
            # Cancelled and skipped runs say nothing about the tests. Look further back.
        return result(UNKNOWN, "no_ci_run", "No finished test run found", retry=False)

    return Check(check_id, project.name, url, run)


def build_checks(config: Config, http: Transport, github_token: str | None = None) -> list[Check]:
    checks = []
    for project in config.projects:
        checks += [_page_check(http, config, project, page) for page in project.pages]
        if project.workflow:
            checks.append(_ci_check(http, config, project, github_token))
    return checks


def _run_safely(check: Check) -> Result:
    try:
        return check.run()
    except Exception as error:  # a bug in one check must not hide the other results
        detail = f"The check crashed: {type(error).__name__}"
        return Result(check.id, check.project, check.url, UNKNOWN, "check_crashed", detail)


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
                results[result.check_id] = replace(result, attempts=attempt)
        todo = [c for c in todo if results[c.id].status != OK and results[c.id].retry]
        if not todo:
            break
    return [results[check.id] for check in checks]
