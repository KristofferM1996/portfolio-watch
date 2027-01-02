"""Turns check results into incidents. Pure logic: no network and no files.

An incident is one failure from start to finish and owns at most one Jira issue. What Jira
still has to be told is kept in `pending`, in order, and stays there until it is delivered.
"""

from datetime import datetime

from .checks import FAIL, OK, UNKNOWN
from .config import slug

KEEP_FIXED = 100  # DynamoDB takes at most 400 KB. The full history is in the run files
KEEP_WAITING = 30  # comments that one issue can have waiting while Jira is down
MONITOR = "monitor"  # the incident key for "Portfolio Watch cannot do its job"


# What people read instead of the internal names.
FAILURES = {
    "page_unreachable": "page does not answer",
    "page_http_error": "page answers with an error",
    "page_content_missing": "page has the wrong content",
    "ci_red": "tests are red",
    "ci_stale": "tests have stopped running",
    "ci_missing": "repository or workflow not found",
    "monitor_blind": "Portfolio Watch cannot check",
}


def empty_state() -> dict:
    return {
        "schema": 1,
        "incidents": [],
        "unknown_streaks": {},
        "runbooks": {},
        "status_page": {},
        "last_run_id": None,
        "last_completed_at": None,
    }


def forget_old(incidents: list[dict]) -> list[dict]:
    """Drop the oldest fixed incidents, but never one that Jira still has to hear about."""
    done = [n for n, i in enumerate(incidents) if i["resolved_at"] and not i["pending"]]
    done.sort(key=lambda n: incidents[n]["resolved_at"])
    old = set(done[:-KEEP_FIXED])
    return [i for n, i in enumerate(incidents) if n not in old]


def _open_incident(state: dict, key: str) -> dict | None:
    return next((i for i in state["incidents"] if i["key"] == key and not i["resolved_at"]), None)


def _monitor_signal(state: dict, results: list[dict], limit: int) -> dict:
    streaks = state["unknown_streaks"]
    state["unknown_streaks"] = streaks = {
        r["check_id"]: streaks.get(r["check_id"], 0) + 1 for r in results if r["status"] == UNKNOWN
    }
    blind = [r for r in results if streaks.get(r["check_id"], 0) >= limit]
    signal = {"check_id": MONITOR, "url": "", "kind": "", "detail": "", "status": OK}
    if blind:
        reasons = "; ".join(f"{r['check_id']}: {r['detail']}" for r in blind)
        signal |= {"status": FAIL, "kind": "monitor_blind", "detail": reasons}
    elif streaks:
        signal["status"] = UNKNOWN
    return signal


def _open(state: dict, signal: dict, now: datetime) -> None:
    key = signal["check_id"]
    state["incidents"].append(
        {
            "id": f"{slug(key)}-{now:%Y%m%dt%H%M%S}",
            "key": key,
            "kind": signal["kind"],
            "detail": signal["detail"],
            "url": signal["url"],
            "opened_at": now.isoformat(),
            "resolved_at": None,
            "issue": None,
            "issue_deleted": False,
            "runbook_linked": False,
            "noted": [f"{now:%Y-%m-%d}-{signal['kind']}"],  # the issue itself says this
            "pending": [
                {
                    "op": "create",
                    "kind": signal["kind"],
                    "detail": signal["detail"],
                    "attempted_at": None,
                }
            ],
        }
    )


def _comment(incident: dict, name: str, text: str, runbook: str = "") -> None:
    if incident["issue_deleted"]:
        return
    ref = f"{incident['id']}-{name}"
    incident["pending"].append(
        {"op": "comment", "ref": ref, "text": text, "runbook": runbook, "attempted_at": None}
    )
    # If Jira is down for months, the newest comments say enough. One that may have arrived is kept.
    waiting = [op for op in incident["pending"] if op["op"] == "comment" and not op["attempted_at"]]
    for op in waiting[:-KEEP_WAITING]:
        incident["pending"].remove(op)


def _resolve(incident: dict, now: datetime, text: str) -> None:
    incident["resolved_at"] = now.isoformat()
    _comment(incident, "resolved", text)
    if not incident["issue_deleted"]:
        incident["pending"].append({"op": "close"})


def apply_results(state: dict, results: list[dict], now: datetime, unknown_limit: int) -> None:
    signals = [*results, _monitor_signal(state, results, unknown_limit)]
    for signal in signals:
        incident = _open_incident(state, signal["check_id"])
        if signal["status"] == FAIL and incident is None:
            _open(state, signal, now)
        elif signal["status"] == FAIL:
            incident["kind"], incident["detail"] = signal["kind"], signal["detail"]
            # At most one comment per day and failure type, however often we run.
            today = f"{now:%Y-%m-%d}"
            note = f"{today}-{signal['kind']}"
            incident["noted"] = [n for n in incident["noted"] if n.startswith(today)]
            if note not in incident["noted"]:
                incident["noted"].append(note)
                what = FAILURES[signal["kind"]]
                text = f"Still failing on {now:%Y-%m-%d}: {what}. {signal['detail']}"
                _comment(incident, note, text, signal["kind"])
        elif signal["status"] == OK and incident:
            _resolve(incident, now, f"Working again on {now:%Y-%m-%d %H:%M} UTC. Closing.")
        # unknown: we know nothing new, so an incident is neither opened nor closed

    watched = {signal["check_id"] for signal in signals}
    for incident in state["incidents"]:
        if not incident["resolved_at"] and incident["key"] not in watched:
            _resolve(incident, now, "This check was removed from projects.toml. Closing.")
    state["incidents"] = forget_old(state["incidents"])
