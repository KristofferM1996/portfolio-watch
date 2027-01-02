import importlib.util
import json
from pathlib import Path

import pytest

from portfolio_watch.playground import OneAtATime, Playground

PAGE = "fpl-assistant/page/home"


@pytest.fixture
def watch(tmp_path):
    return Playground(str(tmp_path / "data"))


def morning(watch, *broken, trouble=""):
    return json.loads(watch.morning(json.dumps(broken), trouble))


def test_a_lost_answer_gives_one_issue_that_is_closed_when_the_page_works(watch):
    first = morning(watch, PAGE, trouble="lost")
    assert first["results"][PAGE] == "fail"
    assert [c["what"] for c in first["calls"] if not c["answered"]] == ["create"]
    assert (len(first["issues"]), first["waiting"]) == (1, 1)

    second = morning(watch, PAGE)
    assert "create" not in [c["what"] for c in second["calls"]]
    assert second["calls"][0] == {"what": "search", "found": ["DEMO-1"], "answered": True}
    assert (len(second["issues"]), second["waiting"]) == (1, 0)

    third = morning(watch)
    assert third["issues"][0]["done"]


def test_red_tests_and_a_broken_page_are_two_issues(watch):
    day = morning(watch, PAGE, "order-sync/tests")
    assert {i["title"] for i in day["issues"]} == {
        f"{PAGE}: page answers with an error",
        "order-sync/tests: tests are red",
    }
    assert "22 of 24 checks OK" in day["page"]


def test_a_dead_connection_is_not_blamed_on_the_projects(watch):
    assert set(morning(watch, trouble="offline")["results"].values()) == {"unknown"}
    assert morning(watch, trouble="offline")["issues"] == []
    (issue,) = morning(watch)["issues"]
    assert issue["title"] == "Portfolio Watch cannot check"
    assert issue["done"]


def test_jira_hears_everything_when_it_is_back(watch):
    down = morning(watch, PAGE, trouble="jira")
    assert (down["issues"], down["waiting"]) == ([], 1)
    back = morning(watch, PAGE)
    assert (len(back["issues"]), back["waiting"]) == (1, 0)


def test_the_browser_version_keeps_the_order():
    with OneAtATime(max_workers=8) as pool:
        assert list(pool.map(str, [3, 1, 2])) == ["3", "1", "2"]


def test_two_lost_answers_in_a_row_give_one_issue(watch):
    first = morning(watch, PAGE, trouble="lost")
    assert not first["issues"][0]["known"]
    down = morning(watch, PAGE, trouble="jira")
    assert not down["issues"][0]["known"]
    morning(watch, PAGE, trouble="lost")
    last = morning(watch, PAGE)
    assert (len(last["issues"]), last["waiting"]) == (1, 0)
    assert last["issues"][0]["known"]
    assert morning(watch)["issues"][0]["done"]


def test_the_web_page_gets_its_buttons_from_the_program(watch):
    source = Path(__file__).parents[1] / "scripts" / "build_demo.py"
    spec = importlib.util.spec_from_file_location("build_demo", source)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    shown = [
        f"{project}/{check}" for project, found in build.project_checks().items() for check in found
    ]
    assert sorted(shown) == sorted(c["id"] for c in json.loads(watch.checks()))
