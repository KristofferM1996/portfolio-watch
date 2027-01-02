"""An in-memory Jira and Confluence behind the same HTTP function as the real ones.

The clients cannot tell the difference, so the tests cover the requests too. The fake follows
Atlassian's documentation as far as we use it. It is not proof that the real service agrees.
"""

import json
import re
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

from .confluence import is_well_formed
from .http import NetworkError, Response


def _json(status: int, data: object = None) -> Response:
    return Response(status, b"" if data is None else json.dumps(data).encode())


class FakeAtlassian:
    def __init__(self, data: dict | None = None):
        self.data = data or {"issues": {}, "pages": {}}
        self.down: set[str] = set()  # "jira", "confluence"
        self.site_gone = False  # Atlassian answers 404 to everything
        self.lose_answer_to: list[tuple[str, str]] = []  # (method, end of path), used once
        self.search_is_behind = False
        self.before_put: Callable[[], None] | None = None  # a person saving at the same time
        self.calls: list[tuple[str, str]] = []

    def finish_indexing(self) -> None:
        """Jira's search is minutes behind, not days. By the next morning it knows every issue."""
        for issue in self.issues.values():
            issue.pop("unindexed", None)

    # What a test, or the demo, looks at
    @property
    def issues(self) -> dict:
        return self.data["issues"]

    def page(self, title: str) -> dict | None:
        return next((p for p in self.data["pages"].values() if p["title"] == title), None)

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None) -> Response:
        parts = urlsplit(url)
        path, query = parts.path, parse_qs(parts.query)
        self.calls.append((method, path))
        service = "confluence" if path.startswith("/wiki/") else "jira"
        if service in self.down:
            raise NetworkError("TimeoutError")
        if self.site_gone:
            return _json(404, {})
        data = json.loads(body) if body else {}
        handler = self._confluence if service == "confluence" else self._jira
        answer = handler(method, path, query, data)
        for lost in self.lose_answer_to:
            if method == lost[0] and path.endswith(lost[1]):
                self.lose_answer_to.remove(lost)
                raise NetworkError("TimeoutError")
        return answer

    def _jira(self, method: str, path: str, query: dict, data: dict) -> Response:
        path = path.removeprefix("/rest/api/3")
        if (method, path) == ("POST", "/search/jql"):
            return _json(200, {"issues": self._search(data["jql"])})
        if (method, path) == ("POST", "/issue"):
            fields = data["fields"]
            labels_ok = all(re.fullmatch(r"\S{1,255}", label) for label in fields["labels"])
            if not labels_ok or len(fields["summary"]) > 255 or "\n" in fields["summary"]:
                return _json(400, {"errors": {}})
            if fields["description"]["type"] != "doc":
                return _json(400, {"errors": {}})
            key = f"{fields['project']['key']}-{len(self.issues) + 1}"
            self.issues[key] = {**fields, "status": "new", "comments": []}
            if self.search_is_behind:
                self.issues[key]["unindexed"] = True
            return _json(201, {"id": str(10000 + len(self.issues)), "key": key})

        if method == "GET" and path.startswith("/project/"):
            return _json(200, {"key": path.removeprefix("/project/")})

        match = re.fullmatch(r"/issue/([^/]+)(/\w+)?", path)
        issue = self.issues.get(match[1]) if match else None
        if issue is None:
            return _json(404, {})
        category = {"statusCategory": {"key": issue["status"]}}
        match method, match[2]:
            case "GET", None:
                return _json(200, {"fields": {"status": category}})
            case "GET", "/comment":
                return _json(200, {"comments": [{"body": c} for c in issue["comments"]]})
            case "POST", "/comment":
                issue["comments"].append(data["body"])
                return _json(201, {"id": "1"})
            case "GET", "/transitions":
                steps = [("11", "new"), ("21", "indeterminate"), ("31", "done")]
                found = [{"id": i, "to": {"statusCategory": {"key": k}}} for i, k in steps]
                return _json(200, {"transitions": found})
            case "POST", "/transitions":
                steps = {"11": "new", "21": "indeterminate", "31": "done"}
                issue["status"] = steps[data["transition"]["id"]]
                return Response(204)
        return _json(405, {})

    def _search(self, jql: str) -> list[dict]:
        label = re.search(r'labels = "([^"]+)"', jql)[1]
        only_open = "statusCategory != Done" in jql
        return [
            {"id": key, "key": key, "fields": {}}
            for key, issue in self.issues.items()
            if label in issue["labels"]
            and not (only_open and issue["status"] == "done")
            and not (issue.get("unindexed") and self.search_is_behind)
        ]

    def _confluence(self, method: str, path: str, query: dict, data: dict) -> Response:
        pages = self.data["pages"]
        path = path.removeprefix("/wiki/api/v2")
        if (method, path) == ("GET", "/spaces"):
            return _json(200, {"results": [{"id": "1", "key": query["keys"][0]}]})
        if (method, path) == ("GET", "/pages"):
            found = self.page(query["title"][0])
            return _json(200, {"results": [found] if found else []})
        if method in ("POST", "PUT") and not is_well_formed(data["body"]["value"]):
            return _json(400, {})
        if (method, path) == ("POST", "/pages"):
            if self.page(data["title"]):
                return _json(400, {})
            page = {
                "id": str(len(pages) + 1),
                "status": "current",
                "title": data["title"],
                "version": {"number": 1},
                "body": {"storage": {"value": data["body"]["value"]}},
            }
            pages[page["id"]] = page
            return _json(200, page)
        page = pages.get(path.removeprefix("/pages/"))
        if page is None:
            return _json(404, {})
        if method == "PUT":
            if self.before_put:
                action, self.before_put = self.before_put, None
                action()
            if data["version"]["number"] != page["version"]["number"] + 1:
                return _json(409, {})
            page["title"] = data["title"]
            page["version"] = {"number": data["version"]["number"]}
            page["body"] = {"storage": {"value": data["body"]["value"]}}
        return _json(200, page)

    def edit_page(self, title: str, change: Callable[[str], str]) -> None:
        """What a person does in the editor."""
        page = self.page(title)
        page["body"] = {"storage": {"value": change(page["body"]["storage"]["value"])}}
        page["version"] = {"number": page["version"]["number"] + 1}


class FakeWeb:
    """The checked sites, GitHub's API and the control site, all healthy until told otherwise."""

    def __init__(self, config):
        self.config = config
        self.answers: dict[str, Response | Exception] = {}
        self.queue: dict[str, list[Response | Exception]] = {}  # used first, one at a time
        self.offline = False
        self.calls: list[str] = []
        self.headers: list[dict] = []

    def set_tests(self, project: str, *runs: tuple[str, str]) -> None:
        """runs: (event, conclusion), newest first."""
        found = [
            {"event": e, "conclusion": c, "html_url": f"https://github.com/run/{n}"}
            for n, (e, c) in enumerate(runs, start=1)
        ]
        self.answers[f"/{project}/actions/"] = _json(200, {"workflow_runs": found})

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None) -> Response:
        self.calls.append(url)
        self.headers.append(headers)
        if self.offline:
            raise NetworkError("gaierror")
        answer = self._answer(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _answer(self, url: str) -> Response | Exception:
        if self.queue.get(url):
            return self.queue[url].pop(0)
        for part, answer in self.answers.items():
            if url == part or (part.startswith("/") and part in url):
                return answer
        if url.startswith("https://api.github.com/"):
            run = {"event": "push", "conclusion": "success", "html_url": "https://github.com/run/1"}
            return _json(200, {"workflow_runs": [run]})
        for project in self.config.projects:
            for page in project.pages:
                if url == page.url:
                    return Response(
                        200, f'<script src="./app.js"></script>{page.must_contain}'.encode()
                    )
        return Response(200, b"ok")
