"""Builds the part of the status page that we own. Confluence storage format is XHTML."""

from datetime import datetime
from html import escape

from .checks import FAIL, OK, UNKNOWN
from .store import RECENT_RUNS

LABEL = {OK: "OK", FAIL: "DOWN", UNKNOWN: "NOT CHECKED"}
COLOUR = {OK: "Green", FAIL: "Red", UNKNOWN: "Yellow"}


def uptime(runs: list[dict], check_id: str) -> tuple[int, int]:
    """(days ok, days measured). A day with a failure is not ok. A day where the check
    itself failed is not measured, so it is neither up nor down."""
    days: dict[str, bool] = {}
    for run in runs:
        for result in run["results"]:
            if result["check_id"] == check_id and result["status"] != UNKNOWN:
                day = run["started_at"][:10]
                days[day] = days.get(day, True) and result["status"] == OK
    return sum(days.values()), len(days)


def describe_uptime(ok: int, measured: int) -> str:
    if not measured:
        return "not measured yet"
    return f"{100 * ok / measured:.0f}%, {measured} {'day' if measured == 1 else 'days'}"


def _badge(status: str) -> str:
    return (
        '<ac:structured-macro ac:name="status">'
        f'<ac:parameter ac:name="colour">{COLOUR[status]}</ac:parameter>'
        f'<ac:parameter ac:name="title">{LABEL[status]}</ac:parameter></ac:structured-macro>'
    )


def _link(url: str, text: str) -> str:
    return f'<a href="{escape(url)}">{escape(text)}</a>' if url else escape(text)


def _table(headings: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headings)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><tbody><tr>{head}</tr>{body}</tbody></table>"


def _duration(incident: dict) -> str:
    start, end = (datetime.fromisoformat(incident[k]) for k in ("opened_at", "resolved_at"))
    hours = (end - start).total_seconds() / 3600
    if hours < 1:
        return "less than an hour"
    if hours >= 48:
        return f"{hours / 24:.0f} days"
    return f"{hours:.0f} {'hour' if round(hours) == 1 else 'hours'}"


def _box(kind: str, text: str) -> str:
    """A coloured box. Confluence calls the green one "tip" and the red one "warning"."""
    return (
        f'<ac:structured-macro ac:name="{kind}"><ac:rich-text-body><p>{text}</p>'
        "</ac:rich-text-body></ac:structured-macro>"
    )


def _project_rows(results: list[dict], runs: list[dict]) -> list[list[str]]:
    """One row per project. Every check keeps its own uptime and its own number of days."""
    rows: dict[str, dict[str, str]] = {}
    for r in results:
        cells = rows.setdefault(r["project"], {"page": "", "tests": ""})
        kind, _, page = r["check_id"].removeprefix(f"{r['project']}/").partition("/")
        measured = escape(describe_uptime(*uptime(runs, r["check_id"])))
        name = _link(r["url"], page or kind)
        # Without this, a workflow that has stopped running would look fine forever.
        tested = f", last run {escape(r['tested_at'][:10])}" if r.get("tested_at") else ""
        cells[kind] += f"<p>{_badge(r['status'])} {name} {measured}{tested}</p>"
    return [
        [
            f"<strong>{escape(project)}</strong>",
            cells["tests"] or "None on GitHub",
            cells["page"] or "No website",
        ]
        for project, cells in rows.items()
    ]


def status_section(state: dict, runs: list[dict], issue_url, demo: bool = False) -> str:
    latest = runs[-1]
    results = latest["results"]
    good = sum(r["status"] == OK for r in results)
    down = sum(r["status"] == FAIL for r in results)
    unknown = sum(r["status"] == UNKNOWN for r in results)

    def issue(incident: dict) -> str:
        key = incident["issue"]
        if incident["issue_deleted"]:
            return f"{escape(key)}, deleted in Jira"
        return _link(issue_url(key), key) if key else "not sent to Jira yet"

    parts = []
    if demo:
        parts.append("<p><strong>DEMO DATA. Nothing on this page was measured.</strong></p>")
    summary = f"<strong>{good} of {len(results)} checks OK.</strong>"
    if down:
        summary += f" {down} down."
    if unknown:
        summary += f" {unknown} could not be checked."
    parts.append(_box("warning" if down else "note" if unknown else "tip", summary))
    parts.append(
        f"<p>Last check: {latest['started_at'][:16].replace('T', ' ')} UTC. "
        "If this is more than a day old, Portfolio Watch has stopped.</p>"
    )
    ongoing = [i for i in state["incidents"] if not i["resolved_at"]]
    fixed = [i for i in state["incidents"] if i["resolved_at"]]
    fixed = sorted(fixed, key=lambda i: i["resolved_at"])[-10:]
    parts.append("<h2>Open incidents</h2>")
    if ongoing:
        rows = [
            [escape(i["key"]), i["opened_at"][:10], issue(i), escape(i["detail"])] for i in ongoing
        ]
        parts.append(_table(["What", "Since", "Issue", "Details"], rows))
    else:
        parts.append("<p>None.</p>")
    not_ok = [r for r in results if r["status"] == UNKNOWN]
    if not_ok:
        parts.append("<h2>Could not be checked</h2>")
        rows = [[escape(r["check_id"]), escape(r["detail"])] for r in not_ok]
        parts.append(_table(["What", "Why"], rows))
    parts.append("<h2>Projects</h2>")
    parts.append(
        f"<p>Uptime and the number of days measured, from the last {RECENT_RUNS} runs.</p>"
    )
    parts.append(_table(["Project", "Tests", "Website"], _project_rows(results, runs)))
    if fixed:
        parts.append("<h2>Recently fixed</h2>")
        rows = [
            [escape(i["key"]), i["resolved_at"][:10], _duration(i), issue(i)]
            for i in reversed(fixed)
        ]
        parts.append(_table(["What", "Fixed", "Time to fix", "Issue"], rows))
    return "".join(parts)
