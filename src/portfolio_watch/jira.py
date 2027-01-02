"""The few Jira Cloud REST v3 calls we need, and the rules that prevent duplicate issues."""

from collections.abc import Callable
from datetime import datetime, timedelta

from .atlassian import Api, AtlassianError
from .config import slug
from .incidents import FAILURES, MONITOR

# Jira's search index can lag behind by minutes. After a lost answer we wait this long
# before an empty search result is taken as proof that the issue was never created.
SEARCH_GRACE = timedelta(hours=1)


def document(*paragraphs: str | tuple[str, str]) -> dict:
    """Atlassian Document Format. A paragraph is plain text, or (text, link)."""
    content = []
    for paragraph in paragraphs:
        text, link = paragraph if isinstance(paragraph, tuple) else (paragraph, None)
        if not text:
            continue  # Jira refuses a whole issue with an empty text in it
        node = {"type": "text", "text": text}
        if link:
            node["marks"] = [{"type": "link", "attrs": {"href": link}}]
        content.append({"type": "paragraph", "content": [node]})
    return {"type": "doc", "version": 1, "content": content}


class Jira:
    def __init__(self, api: Api, project_key: str, issue_type: str = "Task"):
        self._api = api
        self.project_key = project_key
        self.issue_type = issue_type

    def find(self, label: str, only_open: bool = False) -> list[str]:
        jql = f'project = "{self.project_key}" AND labels = "{label}"'
        if only_open:
            jql += " AND statusCategory != Done"
        query = {"jql": jql + " ORDER BY created ASC", "fields": ["status"], "maxResults": 50}
        found = self._api.call("POST", "/rest/api/3/search/jql", query)
        return [issue["key"] for issue in found["issues"]]

    def create(self, summary: str, description: dict, labels: list[str]) -> str:
        fields = {
            "project": {"key": self.project_key},
            "issuetype": {"name": self.issue_type},
            "summary": summary[:250],
            "description": description,
            "labels": labels,
        }
        return self._api.call("POST", "/rest/api/3/issue", {"fields": fields})["key"]

    def is_open_to_us(self) -> bool:
        """Jira also answers 404 when the site is closed or we have lost access."""
        try:
            self._api.call("GET", f"/rest/api/3/project/{self.project_key}")
        except AtlassianError:
            return False
        return True

    def has_comment(self, issue: str, ref: str) -> bool:
        path = f"/rest/api/3/issue/{issue}/comment?orderBy=-created&maxResults=100"
        return any(ref in str(c["body"]) for c in self._api.call("GET", path)["comments"])

    def comment(self, issue: str, body: dict) -> None:
        self._api.call("POST", f"/rest/api/3/issue/{issue}/comment", {"body": body})

    def close(self, issue: str) -> None:
        status = self._api.call("GET", f"/rest/api/3/issue/{issue}?fields=status")
        if status["fields"]["status"]["statusCategory"]["key"] == "done":
            return
        path = f"/rest/api/3/issue/{issue}/transitions"
        for transition in self._api.call("GET", path)["transitions"]:
            if transition["to"]["statusCategory"]["key"] == "done":
                self._api.call("POST", path, {"transition": {"id": transition["id"]}})
                return
        raise AtlassianError(f"{issue}: the workflow has no transition to a done status", 409)


def _runbook(state: dict, kind: str) -> list[tuple[str, str]]:
    url = state["runbooks"].get(kind)
    return [(f"Runbook: {FAILURES[kind]}", url)] if url else []


def _create(
    jira: Jira, state: dict, incident: dict, now: datetime, checkpoint: Callable[[], None]
) -> bool:
    """Create the issue, or find the one we already have. False means: ask again next run."""
    op = incident["pending"][0]
    label = f"pw-incident-{incident['id']}"
    check_label = f"pw-check-{slug(incident['key'])}"

    if op["attempted_at"]:
        existing = jira.find(label)
        if not existing and now - datetime.fromisoformat(op["attempted_at"]) < SEARCH_GRACE:
            return False
    else:
        # If our own state was lost, an open issue for this check is the one to continue.
        known = {i["issue"] for i in state["incidents"]}
        existing = [key for key in jira.find(check_label, only_open=True) if key not in known]
    if existing:
        incident["issue"] = existing[0]
        # If our own state was lost, the issue is most likely made with a link like all the others.
        incident["runbook_linked"] = op.get("linked", True)
        return True

    # The failure may have changed since. That is told in a comment, after this.
    kind = op.get("kind", incident["kind"])
    title = FAILURES[kind]
    if incident["key"] != MONITOR:
        title = f"{incident['key']}: {title}"
    links = _runbook(state, kind)
    address = [(incident["url"], incident["url"])] if incident["url"] else []
    # Write down that we are about to create it. If the answer is lost, or we crash,
    # the next run knows that it has to search first.
    op["attempted_at"], op["linked"] = now.isoformat(), bool(links)
    checkpoint()
    try:
        incident["issue"] = jira.create(
            title,
            document(
                op["detail"],
                *address,
                f"First seen {incident['opened_at'][:16].replace('T', ' ')} UTC.",
                *links,
                "Created by Portfolio Watch. It comments while this lasts and closes it after.",
            ),
            ["portfolio-watch", check_label, label],
        )
    except AtlassianError as error:
        if not error.uncertain:
            op["attempted_at"] = None  # Jira said no, so nothing was created
            raise
        try:
            existing = jira.find(label)
        except AtlassianError:
            existing = []
        if not existing:
            raise
        incident["issue"] = existing[0]
    incident["runbook_linked"] = bool(links)
    return True


def _comment(
    jira: Jira, state: dict, incident: dict, op: dict, now: datetime, checkpoint: Callable
) -> None:
    if op["attempted_at"] and jira.has_comment(incident["issue"], op["ref"]):
        return
    op["attempted_at"] = now.isoformat()
    checkpoint()
    body = document(op["text"], *_runbook(state, op["runbook"]), f"ref: {op['ref']}")
    jira.comment(incident["issue"], body)


def _link_late_runbook(incident: dict, state: dict) -> None:
    """Confluence was down when the issue was created. Add the link once it exists."""
    links = _runbook(state, incident["kind"])
    if incident["runbook_linked"] or incident["resolved_at"] or not links:
        return
    incident["pending"].append(
        {
            "op": "comment",
            "ref": f"{incident['id']}-runbook",
            "text": "The runbook for this failure is ready.",
            "runbook": incident["kind"],
            "attempted_at": None,
        }
    )
    incident["runbook_linked"] = True


def deliver(
    jira: Jira, state: dict, now: datetime, checkpoint: Callable[[], None]
) -> list[tuple[str, bool]]:
    """Send everything that is pending. What fails stays pending. Returns what went wrong, and if
    it can be worth trying again in a moment."""
    problems = []
    for incident in state["incidents"]:
        if incident["issue"] and not incident["issue_deleted"]:
            _link_late_runbook(incident, state)
        try:
            while incident["pending"]:
                op = incident["pending"][0]
                if op["op"] == "create":
                    if not _create(jira, state, incident, now, checkpoint):
                        text = f"{incident['key']}: waiting to see if the issue exists"
                        problems.append((text, False))
                        break
                elif op["op"] == "comment":
                    _comment(jira, state, incident, op, now, checkpoint)
                else:
                    jira.close(incident["issue"])
                incident["pending"].pop(0)
                checkpoint()
        except AtlassianError as error:
            if error.status == 404 and incident["issue"] and jira.is_open_to_us():
                # Someone deleted the issue. Respect that: stop updating, do not make a new one.
                incident["issue_deleted"] = True
                incident["pending"] = []
                checkpoint()
                continue
            problems.append((str(error), error.temporary))
            checkpoint()
            if error.down:
                break
    return problems
