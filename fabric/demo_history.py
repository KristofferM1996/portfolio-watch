"""Made-up history for the demo report. Made-up projects too, so that it cannot be mistaken for a
claim about the real ones. Every run is marked as demo data."""

from datetime import UTC, datetime, timedelta

PROJECTS = tuple(f"demo-{n}" for n in ("api", "blog", "docs", "map", "news", "quiz", "shop"))
# check, failure, first day, number of days
FAILURES = (
    ("demo-shop/page/home", "page_http_error", 4, 2),
    ("demo-shop/page/home", "page_content_missing", 17, 1),
    ("demo-blog/page/home", "page_http_error", 9, 1),
    ("demo-blog/tests", "ci_red", 20, 4),
    ("demo-api/tests", "ci_red", 12, 3),
    ("demo-api/tests", "ci_red", 28, 2),
)


def demo_runs() -> list[dict]:
    runs = []
    for day in range(30):
        now = datetime(2030, 1, 1, 5, 30, tzinfo=UTC) + timedelta(days=day)
        results = []
        for project in PROJECTS:
            for check in ("page/home", "tests"):
                check_id = f"{project}/{check}"
                kind = next(
                    (
                        k
                        for c, k, first, n in FAILURES
                        if c == check_id and first <= day < first + n
                    ),
                    "",
                )
                status = "fail" if kind else "ok"
                if day == 14 and check == "tests":
                    status, kind = "unknown", "github_unavailable"
                results.append(
                    {"check_id": check_id, "project": project, "status": status, "kind": kind}
                )
        runs.append({"started_at": now.isoformat(), "results": results, "demo": True})
    return runs
