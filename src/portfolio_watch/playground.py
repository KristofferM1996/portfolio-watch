"""The program behind the web page, where a visitor decides what breaks.

Everything here is the real program except the surroundings: the sites, Jira and Confluence are
the same fakes as in the tests. In the browser it runs on Pyodide, which is Python for the web.
"""

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import checks
from .atlassian import Api
from .config import DEFAULT_CONFIG, load_config
from .confluence import STATUS_TITLE, Confluence, managed_part
from .fakes import FakeAtlassian, FakeWeb
from .http import NetworkError, Response
from .jira import Jira
from .run import Links, run_once
from .store import LocalStore


class OneAtATime:
    """A browser page has no threads, so the checks run one after the other."""

    def __init__(self, max_workers: int):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    map = staticmethod(map)


if sys.platform == "emscripten":
    checks.ThreadPoolExecutor = OneAtATime


def _text(document: dict) -> list[str]:
    paragraphs = ["".join(n["text"] for n in p["content"]) for p in document["content"]]
    return [p for p in paragraphs if not p.startswith("ref: ")]


def _describe(method: str, path: str, sent: dict, answer: Response | None) -> dict | None:
    """One request to Jira in words, or None if it changes nothing and says little."""
    path = path.removeprefix("/rest/api/3")
    key = m[1] if (m := re.match(r"/issue/([^/]+)", path)) else ""
    found = json.loads(answer.body) if answer and answer.body else {}
    if path == "/search/jql":
        keys = [issue["key"] for issue in found.get("issues", [])]
        return {"what": "search", "found": keys}
    if (method, path) == ("POST", "/issue"):
        return {"what": "create", "key": found.get("key", "")}
    if method == "POST" and path.endswith("/comment"):
        return {"what": "comment", "key": key, "text": _text(sent["body"])[0]}
    if method == "GET" and path.endswith("/comment"):
        return {"what": "look for comment", "key": key}
    if method == "POST" and path.endswith("/transitions"):
        return {"what": "close", "key": key}
    return None


class Playground:
    def __init__(self, folder: str):
        self.config = load_config(DEFAULT_CONFIG)
        self.web, self.atlassian = FakeWeb(self.config), FakeAtlassian()
        self.store = LocalStore(Path(folder))
        self.now = datetime(2030, 1, 1, 6, 0, tzinfo=UTC)
        self.calls: list[dict] = []

    def checks(self) -> str:
        found = checks.build_checks(self.config, self.web)
        return json.dumps([{"id": c.id, "project": c.project} for c in found])

    def _send(self, method: str, url: str, headers: dict, body: bytes | None) -> Response:
        path = re.sub(r"^https://[^/]+|\?.*$", "", url)
        answer = None
        try:
            answer = self.atlassian(method, url, headers, body)
            return answer
        except NetworkError:
            raise
        finally:
            if path.startswith("/rest/"):
                call = _describe(method, path, json.loads(body) if body else {}, answer)
                if call:
                    self.calls.append(call | {"answered": answer is not None})

    def _break(self, broken: list[str]) -> None:
        self.web.answers.clear()
        pages = {f"{p.name}/page/{g.id}": g.url for p in self.config.projects for g in p.pages}
        for check in broken:
            if check in pages:
                self.web.answers[pages[check]] = Response(404)
            else:
                self.web.set_tests(check.removesuffix("/tests"), ("push", "failure"))

    def morning(self, broken: str, trouble: str) -> str:
        """`trouble`: "", "lost" (Jira saves it, but never answers), "jira" (down) or "offline"."""
        self._break(json.loads(broken))
        self.atlassian.finish_indexing()
        self.web.offline = trouble == "offline"
        self.atlassian.down = {
            "jira": {"jira"},
            "offline": {"jira", "confluence"},
        }.get(trouble, set())
        lost = trouble == "lost"
        self.atlassian.lose_answer_to = [("POST", "/issue"), ("POST", "/comment")] if lost else []
        self.atlassian.search_is_behind = lost
        self.calls = []
        api = Api(self._send, "https://demo.invalid", {})
        today = self.now
        summary = run_once(
            self.config,
            self.web,
            self.store,
            Jira(api, "DEMO"),
            Confluence(api, "DEMO"),
            Links(lambda key: f"#{key}", lambda page: f"#page-{page}"),
            clock=lambda: today,
            sleep=lambda _: None,
            demo=True,
        )
        self.now += timedelta(days=1)
        page = self.atlassian.page(STATUS_TITLE)
        body = page["body"]["storage"]["value"] if page else ""
        start, end = managed_part(body) if body else (0, 0)
        incidents = self.store.load_state()["incidents"]
        known = {i["issue"] for i in incidents}
        return json.dumps(
            {
                "date": f"{today:%Y-%m-%d}",
                "results": {r["check_id"]: r["status"] for r in summary.results},
                "issues": [
                    {
                        "key": key,
                        "title": issue["summary"],
                        "done": issue["status"] == "done",
                        "known": key in known or issue["status"] == "done",
                        "text": _text(issue["description"]),
                        "comments": [_text(c)[0] for c in issue["comments"]],
                    }
                    for key, issue in self.atlassian.issues.items()
                ],
                "calls": self.calls,
                "waiting": sum(len(i["pending"]) for i in incidents),
                "page": body[start:end],
            }
        )
