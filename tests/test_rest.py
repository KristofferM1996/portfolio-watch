import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import PAGE

from portfolio_watch import checks as checks_module
from portfolio_watch import cli, http
from portfolio_watch.checks import FAIL, OK, UNKNOWN
from portfolio_watch.cli import main
from portfolio_watch.config import DEFAULT_CONFIG, load_config
from portfolio_watch.fakes import FakeWeb
from portfolio_watch.http import Response
from portfolio_watch.render import describe_uptime, status_section, uptime
from portfolio_watch.run import is_stale
from portfolio_watch.store import LocalStore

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
        ("unknown_runs_before_issue = 2", "unknown_runs_before_issue = 0"),
        ("retry_delays_seconds = [30, 90]", "retry_delays_seconds = [-1]"),
        ("https://www.gstatic", "http://www.gstatic"),
        ('workflow = "ci.yml"', 'workflow = "ci.yml?x=1"'),
        ('name = "order-sync"', 'name = "ørder-sync"'),
        ('name = "chess-review"', 'name = "chess-review"\nbranch = "a b"'),
    ],
)
def test_mistakes_in_the_config_are_refused(tmp_path, change):
    text = DEFAULT_CONFIG.read_text("utf-8")
    assert change[0] in text
    (tmp_path / "bad.toml").write_text(text.replace(*change), "utf-8")
    with pytest.raises((ValueError, TypeError)):
        load_config(tmp_path / "bad.toml")


def test_two_checks_with_the_same_jira_label_are_refused(tmp_path):
    text = DEFAULT_CONFIG.read_text("utf-8").replace('id = "archive"', 'id = "tests"')
    text = text.replace('name = "order-sync"', 'name = "football-ratings-page"')
    (tmp_path / "bad.toml").write_text(text, "utf-8")
    with pytest.raises(ValueError, match="share a Jira label"):
        load_config(tmp_path / "bad.toml")


def test_an_empty_project_list_is_refused(tmp_path):
    """It would look like every project was removed, and close every open issue."""
    settings = DEFAULT_CONFIG.read_text("utf-8").split("[[projects]]")[0]
    (tmp_path / "bad.toml").write_text(settings, "utf-8")
    with pytest.raises(ValueError, match="no projects"):
        load_config(tmp_path / "bad.toml")


def test_keys_do_not_follow_redirects_and_http_is_refused(monkeypatch):
    seen = []

    class Answer:
        status = 200
        url = "https://a.test/"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, limit):
            return b"x" * limit

    monkeypatch.setattr(http._opener, "open", lambda r, timeout: seen.append(r) or Answer())
    answer = http.send("GET", "https://a.test/", {"Authorization": "secret"})
    assert (len(answer.body), answer.cut) == (http.MAX_BYTES, True)
    assert seen[0].unredirected_hdrs == {"Authorization": "secret"}
    assert "Authorization" not in seen[0].headers
    with pytest.raises(ValueError):
        http.send("GET", "http://a.test/", {})


def test_a_redirect_is_only_followed_to_https_and_never_for_a_change():
    def follow(method, address):
        request = http.urllib.request.Request("https://a.test/", method=method)
        return http.SafeRedirects().redirect_request(request, None, 302, "", {}, address)

    assert follow("GET", "https://b.test/").full_url == "https://b.test/"
    assert follow("POST", "https://b.test/") is None
    with pytest.raises(http.urllib.error.URLError):
        follow("GET", "http://b.test/")


@pytest.mark.parametrize(("answer", "code"), [(None, 0), (Response(404), 1), (Response(429), 3)])
def test_exit_code_of_check(monkeypatch, capsys, answer, code):
    web = FakeWeb(load_config(DEFAULT_CONFIG))
    if answer:
        web.answers["https://kristofferm1996.github.io/fpl-assistant/"] = answer
    monkeypatch.setattr(cli, "send", web)
    monkeypatch.setattr(
        cli, "run_checks", lambda checks, delays: checks_module.run_checks(checks, ())
    )
    assert main(["check"]) == code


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
        r"|\bghp_\w{20}|\bgithub_pat_\w{20}|\bATATT\w{10}|\bA[KS]IA[A-Z0-9]{16}|onmicrosoft\.com",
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


def test_two_runs_in_the_same_second_are_both_kept(world):
    world.run()
    world.run(after=timedelta(milliseconds=200))
    assert len(world.store.load_runs()) == 2


def test_asking_for_no_runs_gives_none(world):
    world.run()
    assert world.store.load_runs(0) == []


def test_a_late_run_does_not_remove_the_lock_of_the_next(world):
    first, second, third = (LocalStore(world.folder) for _ in range(3))
    assert first.acquire_lock(world.now)
    assert second.acquire_lock(world.now + timedelta(minutes=21))
    first.release_lock()
    assert not third.acquire_lock(world.now + timedelta(minutes=22))
    second.release_lock()
    assert third.acquire_lock(world.now + timedelta(minutes=22))


def test_a_lock_that_disappears_while_it_is_read_is_taken(world, monkeypatch):
    first, second = LocalStore(world.folder), LocalStore(world.folder)
    first.acquire_lock(world.now)
    read = second._read_lock

    def finish_first():
        first.release_lock()
        return read()

    monkeypatch.setattr(second, "_read_lock", finish_first)
    assert second.acquire_lock(world.now)


def test_recently_fixed_shows_what_was_fixed_last():
    def fixed(key, opened, resolved):
        at = {"opened_at": f"2030-01-{opened}T06:00:00+00:00"}
        at["resolved_at"] = f"2030-01-{resolved}T07:00:00+00:00"
        return at | {"key": key, "issue": None, "issue_deleted": False}

    short = [fixed(f"short-{n}", 10 + n, 10 + n) for n in range(10)]
    state = {"incidents": [fixed("long", "01", 28), *short]}
    section = status_section(state, [day(1, OK) | {"results": []}], str)
    assert section.index("long") < section.index("short-9")
    assert "short-0" not in section
    assert "1 hour<" in section
