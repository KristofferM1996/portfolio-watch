import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import PAGE

from portfolio_watch import http
from portfolio_watch.checks import FAIL, OK, UNKNOWN
from portfolio_watch.cli import main
from portfolio_watch.config import DEFAULT_CONFIG, load_config
from portfolio_watch.http import Response
from portfolio_watch.render import describe_uptime, uptime
from portfolio_watch.run import is_stale

ROOT = Path(__file__).parents[1]


def day(number, *statuses):
    results = [{"check_id": "a", "status": s} for s in statuses]
    return {"started_at": f"2030-01-0{number}T06:00:00+00:00", "results": results}


def test_uptime_counts_days_and_leaves_out_what_was_not_measured():
    runs = [day(1, OK), day(2, FAIL), day(2, OK), day(3, UNKNOWN), day(4, OK)]
    assert uptime(runs, "a") == (2, 3)
    assert describe_uptime(2, 3) == "67%, 3 days"
    assert describe_uptime(0, 0) == "not measured yet"


def test_stopped_monitoring_is_noticed(world):
    limit = timedelta(hours=26)
    assert is_stale(world.store.load_state(), world.now, limit)
    world.run()
    state = world.store.load_state()
    assert not is_stale(state, world.now + timedelta(hours=25), limit)
    assert is_stale(state, world.now + timedelta(hours=27), limit)


def test_heartbeat_command_exit_code(world, capsys):
    arguments = ["--data", str(world.folder), "heartbeat"]
    assert main(arguments) == 1
    world.now = datetime.now(UTC) - timedelta(days=1)
    world.run()
    assert main(arguments) == 0


def test_result_is_saved_before_anything_is_sent(world):
    world.web.answers[PAGE] = Response(404)
    world.atlassian.down = {"jira", "confluence"}
    problems = world.run().problems
    saved = world.store.load_runs()[0]
    assert [r["status"] for r in saved["results"]] == ["fail", "ok", "ok"]
    assert "demo" not in saved
    assert problems and "atlassian.test" not in " ".join(problems)


def test_demo_is_labelled(capsys):
    assert main(["--config", str(DEFAULT_CONFIG), "demo"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("DEMO DATA")
    assert output.count("DEMO DATA") == 2
    assert "DEMO-1" in output and "DEMO-2" not in output


def test_real_config_has_eleven_projects_and_thirteen_pages():
    config = load_config(DEFAULT_CONFIG)
    assert len(config.projects) == 11
    assert sum(len(p.pages) for p in config.projects) == 13


@pytest.mark.parametrize(
    "change",
    [
        ('id = "archive"', 'id = "results"'),
        ('name = "order-sync"', 'name = "fpl-assistant"'),
        ("must_contain =", "must_contian ="),
        ('name = "order-sync"\nworkflow = "tests.yml"', 'name = "order-sync"'),
        ("https://kristofferm1996.github.io/fpl", "http://kristofferm1996.github.io/fpl"),
    ],
)
def test_mistakes_in_the_config_are_refused(tmp_path, change):
    text = DEFAULT_CONFIG.read_text("utf-8")
    (tmp_path / "bad.toml").write_text(text.replace(*change), "utf-8")
    with pytest.raises((ValueError, TypeError)):
        load_config(tmp_path / "bad.toml")


def test_keys_do_not_follow_redirects_and_http_is_refused(monkeypatch):
    seen = []

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, limit):
            return b"{}"

    monkeypatch.setattr(
        http.urllib.request, "urlopen", lambda r, timeout: seen.append(r) or Answer()
    )
    http.send("GET", "https://a.test/", {"Authorization": "secret"})
    assert seen[0].unredirected_hdrs == {"Authorization": "secret"}
    assert "Authorization" not in seen[0].headers
    with pytest.raises(ValueError):
        http.send("GET", "http://a.test/", {})


def test_nothing_private_in_the_files_that_will_be_public():
    skip = {
        ".aws-sam",
        ".git",
        "data",
        "notes",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "pyodide",  # downloaded by build_demo.py, which checks its checksum
    }
    # A virtual environment can have any name, and is never uploaded
    skip |= {found.parent.name for found in ROOT.glob("*/pyvenv.cfg")}
    private = re.compile(
        r"[\w.+-]+@[\w-]+\.\w+|\b\d{12}\b|(?<![\w-])(?!name\.|example-site\.)[\w-]+\.atlassian\.net|C:[\\/]Users"
        r"|\bghp_\w{20}|\bATATT\w{10}|\bAKIA\w{16}|onmicrosoft\.com",
        re.I,
    )
    for path in ROOT.rglob("*"):
        if (
            path.is_file()
            and not skip & set(path.relative_to(ROOT).parts)
            and path != Path(__file__)
        ):
            # Also finds text stored inside a picture. What the picture shows is checked by eye.
            assert not private.search(path.read_bytes().decode("utf-8", "replace")), path


def test_runs_are_plain_json_that_can_be_exported(world):
    world.run()
    file = next((world.folder / "runs").glob("*.json"))
    assert set(json.loads(file.read_text("utf-8"))) == {"run_id", "started_at", "results"}
