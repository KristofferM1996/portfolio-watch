"""Microsoft Fabric notebook: reads the history from S3 and builds four tables for the report.

The functions are plain Python, so the same file is tested on a PC. Only the last part needs Fabric.
All tables are rebuilt from the raw files every time, so running it twice gives the same result.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

RAW = "/lakehouse/default/Files/runs"  # a shortcut to the runs/ folder in S3, nothing is copied


FAILURES = {  # the same words as in the Jira issues. A test keeps the two lists equal
    "page_unreachable": "page does not answer",
    "page_http_error": "page answers with an error",
    "page_content_missing": "page has the wrong content",
    "ci_red": "tests are red",
    "ci_stale": "tests have stopped running",
    "ci_missing": "repository or workflow not found",
}


def read_runs(folder: str) -> list[dict]:
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in Path(folder).glob("*.json")]
    if not runs:
        raise ValueError("No runs found. The old tables are left as they were")
    if any(run.get("demo") for run in runs):
        raise ValueError("The folder has demo data, which must never be mixed with real history")
    return sorted(runs, key=lambda run: run["started_at"])


def read_demo(runs: list[dict]) -> list[dict]:
    if not all(run.get("demo") for run in runs):
        raise ValueError("Real history must never be shown as demo data")
    return runs


def build_checks(runs: list[dict]) -> list[dict]:
    """One row per check, described as it was in the latest run that had it."""
    rows = {}
    for run in runs:
        for r in run["results"]:
            kind = "Website" if "/page/" in r["check_id"] else "Tests"
            rows[r["check_id"]] = {
                "check_id": r["check_id"],
                "project": r["project"],
                "check_type": kind,
            }
    return [rows[key] for key in sorted(rows)]


def build_days(runs: list[dict]) -> list[dict]:
    """One row per check and day. A failure makes the day bad. A day where only the check itself
    failed is not measured, and counts neither for nor against the project."""
    days: dict[tuple[str, date], dict] = {}
    for run in runs:
        day = date.fromisoformat(run["started_at"][:10])
        for r in run["results"]:
            row = days.setdefault(
                (r["check_id"], day),
                {"check_id": r["check_id"], "date": day, "measured": 0, "ok": 0},
            )
            if r["status"] == "unknown":
                continue
            good = r["status"] == "ok" and (row["ok"] == 1 or not row["measured"])
            row["measured"], row["ok"] = 1, int(good)
    return [days[key] for key in sorted(days)]


def build_incidents(runs: list[dict]) -> list[dict]:
    """One row per failure from the first bad run to the first good one. The time to fix is as
    exact as the checks are frequent: with one run a day it is rounded up to whole days."""
    incidents, ongoing = [], {}
    for run in runs:
        now = datetime.fromisoformat(run["started_at"])
        results = {r["check_id"]: r for r in run["results"]}
        for check_id in [c for c in ongoing if c not in results]:
            ongoing.pop(check_id)["status"] = "Removed"
        for check_id, r in results.items():
            incident = ongoing.get(check_id)
            if r["status"] == "fail" and incident is None:
                ongoing[check_id] = {
                    "check_id": check_id,
                    "failure_type": FAILURES[r["kind"]],
                    "status": "Open",
                    "opened_date": now.date(),
                    "opened_at": now,
                    "fixed_at": None,
                    "hours_to_fix": None,
                }
                incidents.append(ongoing[check_id])
            elif r["status"] == "fail":
                incident["failure_type"] = FAILURES[r["kind"]]
            elif r["status"] == "ok" and incident:
                hours = (now - incident["opened_at"]).total_seconds() / 3600
                incident |= {"status": "Fixed", "fixed_at": now, "hours_to_fix": round(hours, 2)}
                del ongoing[check_id]
    return incidents


def build_dates(runs: list[dict]) -> list[dict]:
    """Every day from the first run to the last, also days when nothing ran."""
    first, last = (date.fromisoformat(run["started_at"][:10]) for run in (runs[0], runs[-1]))
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [{"date": day, "month": f"{day:%Y-%m}"} for day in days]


SCHEMAS = {
    "checks": "check_id string, project string, check_type string",
    "days": "check_id string, date date, measured int, ok int",
    "incidents": "check_id string, failure_type string, status string, opened_date date, "
    "opened_at timestamp, fixed_at timestamp, hours_to_fix double",
    "dates": "date date, month string",
}


def build_all(runs: list[dict]) -> dict[str, list[dict]]:
    return {
        "checks": build_checks(runs),
        "days": build_days(runs),
        "incidents": build_incidents(runs),
        "dates": build_dates(runs),
    }


if "spark" in globals():  # only inside Fabric
    spark = globals()["spark"]
    demo = globals().get("DEMO_RUNS")  # only set by the demo notebook, which has its own lakehouse
    for name, rows in build_all(read_demo(demo) if demo else read_runs(RAW)).items():
        columns = [part.split()[0] for part in SCHEMAS[name].split(", ")]
        data = [tuple(row[c] for c in columns) for row in rows]
        frame = spark.createDataFrame(data, SCHEMAS[name])
        frame.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(name)
        print(f"{name}: {len(rows)} rows")
