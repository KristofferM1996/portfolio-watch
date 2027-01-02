"""The tables behind the report must say the same as the status page and the Jira issues."""

import importlib.util
import io
import json
import random
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from portfolio_watch.incidents import FAILURES, MONITOR, apply_results, empty_state
from portfolio_watch.render import uptime

SOURCE = Path(__file__).parents[1] / "fabric" / "load_history.py"
spec = importlib.util.spec_from_file_location("load_history", SOURCE)
fabric = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fabric)

START = datetime(2030, 1, 1, 5, 30, tzinfo=UTC)


def make_run(after: timedelta, **statuses: str) -> dict:
    now = START + after
    results = [
        {
            "check_id": f"{name}/page/home",
            "project": name,
            "url": "https://site.test/",
            "status": status,
            "kind": "" if status == "ok" else "page_http_error",
            "detail": "",
        }
        for name, status in statuses.items()
    ]
    return {"run_id": f"{now:%Y%m%dT%H%M%SZ}", "started_at": now.isoformat(), "results": results}


@pytest.mark.parametrize("seed", range(20))
def test_same_answers_as_the_status_page_and_jira(seed):
    chance = random.Random(seed)  # noqa: S311
    runs, state = [], empty_state()
    for n in range(60):
        statuses = {name: chance.choice(["ok", "ok", "fail", "unknown"]) for name in "abc"}
        runs.append(make_run(timedelta(hours=9 * n), **statuses))
        apply_results(state, runs[-1]["results"], START + timedelta(hours=9 * n), 2)

    days = fabric.build_days(runs)
    for name in "abc":
        mine = [d for d in days if d["check_id"] == f"{name}/page/home"]
        totals = sum(d["ok"] for d in mine), sum(d["measured"] for d in mine)
        assert totals == uptime(runs, f"{name}/page/home")

    expected = [
        (i["key"], i["opened_at"], i["resolved_at"])
        for i in state["incidents"]
        if i["key"] != MONITOR
    ]
    found = [
        (i["check_id"], i["opened_at"].isoformat(), i["fixed_at"] and i["fixed_at"].isoformat())
        for i in fabric.build_incidents(runs)
    ]
    assert sorted(found, key=str) == sorted(expected, key=str)


def test_time_to_fix_and_a_removed_check():
    day = timedelta(days=1)
    runs = [
        make_run(0 * day, a="fail", b="fail"),
        make_run(day, a="unknown"),
        make_run(2 * day, a="ok"),
    ]
    fixed, removed = fabric.build_incidents(runs)
    assert (fixed["status"], fixed["hours_to_fix"]) == ("Fixed", 48)
    assert (removed["status"], removed["hours_to_fix"]) == ("Removed", None)


def test_days_without_a_run_are_in_the_calendar_but_not_measured():
    runs = [make_run(timedelta(0), a="ok"), make_run(timedelta(days=3), a="ok")]
    assert len(fabric.build_dates(runs)) == 4
    assert len(fabric.build_days(runs)) == 2


def test_demo_data_and_an_empty_folder_are_refused(tmp_path):
    with pytest.raises(ValueError, match="No runs"):
        fabric.read_runs(tmp_path)
    run = make_run(timedelta(0), a="ok") | {"demo": True}
    (tmp_path / "1.json").write_text(json.dumps(run), "utf-8")
    with pytest.raises(ValueError, match="demo"):
        fabric.read_runs(tmp_path)


def test_columns_match_the_declared_types():
    runs = [make_run(timedelta(0), a="fail"), make_run(timedelta(days=1), a="ok")]
    for name, rows in fabric.build_all(runs).items():
        columns = [part.split()[0] for part in fabric.SCHEMAS[name].split(", ")]
        assert rows and list(rows[0]) == columns


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SOURCE.with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_model_and_the_report_only_use_what_the_notebook_makes():
    report = load("report")
    for table, columns in report.TABLES.values():
        assert list(columns) == [part.split()[0] for part in fabric.SCHEMAS[table].split(", ")]
    for a, column, b, key in report.RELATIONS:
        assert column in report.TABLES[a][1] and key in report.TABLES[b][1]
    for visual in report.visuals():
        for role in visual["visual"].get("query", {}).get("queryState", {}).values():
            for item in role["projections"]:
                table, name = item["queryRef"].split(".")
                assert name in report.TABLES[table][1] or name in report.MEASURES[table]


def test_an_item_on_the_second_part_of_a_list_is_found(monkeypatch):
    api = load("api")
    lists = {
        "/workspaces": {"value": [{"displayName": "A"}], "continuationUri": "next"},
        "next": {"value": [{"displayName": "B", "id": "2"}]},
    }
    client = object.__new__(api.Fabric)
    monkeypatch.setattr(client, "call", lambda method, path: lists[path])
    assert client.find("/workspaces", "B")["id"] == "2"
    assert client.find("/workspaces", "C") is None


def test_demo_data_is_made_up_marked_and_kept_apart(tmp_path):
    runs = load("demo_history").demo_runs()
    assert all(r["project"].startswith("demo-") for run in runs for r in run["results"])
    assert fabric.read_demo(runs) == runs
    assert len(fabric.build_incidents(runs)) == 6
    with pytest.raises(ValueError, match="Real history"):
        fabric.read_demo([make_run(timedelta(0), a="ok")])
    report = load("report")
    assert "DEMO DATA" in json.dumps(report.visuals(demo=True))
    assert "DEMO DATA" not in json.dumps(report.visuals())


def test_the_report_uses_the_same_words_as_jira():
    assert fabric.FAILURES | {"monitor_blind": FAILURES["monitor_blind"]} == FAILURES


def test_fabric_problems_are_explained(monkeypatch):
    api = load("api")
    monkeypatch.setattr(api.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="Azure CLI"):
        api.Fabric()

    client = object.__new__(api.Fabric)
    client._token = "secret"
    seen = []

    def broken(request, timeout):
        seen.append(request)
        raise urllib.error.HTTPError(request.full_url, 502, "", {}, io.BytesIO(b"<html>"))

    monkeypatch.setattr(api.urllib.request, "urlopen", broken)
    with pytest.raises(api.FabricError, match="HTTP 502"):
        client.call("GET", "/workspaces")
    assert "Authorization" not in seen[0].headers


def test_work_that_never_ends_is_given_up(monkeypatch):
    api = load("api")
    clock = [0.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    client = object.__new__(api.Fabric)
    headers = {"Location": "https://x.test/", "Retry-After": "Wed, 21 Oct 2030 07:28:00 GMT"}
    monkeypatch.setattr(client, "_send", lambda *request: (202, headers, {"status": "Running"}))
    with pytest.raises(api.FabricError, match="30 minutes"):
        client.call("POST", "/items")


@pytest.mark.parametrize("works", [True, False])
def test_the_old_key_works_until_fabric_has_the_new_one(monkeypatch, works):
    events = []
    monkeypatch.setitem(sys.modules, "api", load("api"))
    connect = load("connect")

    class Fabric:
        def find(self, path, name):
            url = "https://b.s3.eu-west-1.amazonaws.com"
            return {"id": "7", "connectionDetails": {"path": url}}

        def call(self, method, path, body):
            assert "connectionDetails" not in body
            events.append(f"{method} {path}")
            if not works:
                raise connect.FabricError("no")

    iam = SimpleNamespace(
        list_access_keys=lambda UserName: {"AccessKeyMetadata": [{"AccessKeyId": "old"}]},
        create_access_key=lambda UserName: {
            "AccessKey": {"AccessKeyId": "new", "SecretAccessKey": "s"}
        },
        delete_access_key=lambda UserName, AccessKeyId: events.append(f"delete {AccessKeyId}"),
    )
    monkeypatch.setattr(connect, "Fabric", Fabric)
    monkeypatch.setattr(
        connect.aws, "session", lambda region: SimpleNamespace(client=lambda n: iam)
    )
    outputs = {"FabricUser": "u", "Bucket": "b"}
    monkeypatch.setattr(connect.aws, "deployed_outputs", lambda session, stack: outputs)
    monkeypatch.setattr(connect.time, "sleep", lambda s: None)
    monkeypatch.setattr("builtins.input", lambda text: "")
    monkeypatch.setattr(sys, "argv", ["connect.py"])
    if works:
        connect.main()
        assert events == ["PATCH /connections/7", "delete old"]
    else:
        with pytest.raises(SystemExit):
            connect.main()
        assert events[-1] == "delete new" and "delete old" not in events
