import json
import re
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
    assert "13 of 15 checks OK" in day["page"]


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


def test_the_web_page_lists_the_same_checks_as_the_program(watch):
    script = (Path(__file__).parents[1] / "site" / "app.js").read_text(encoding="utf-8")
    table = re.search(r"const PROJECTS = \{(.*?)\n\};", script, re.S)[1]
    rows = re.findall(r"'([\w-]+)': \[([^\]]*)\]", table)
    shown = [
        f"{project}/{check}" for project, found in rows for check in re.findall(r"'([^']+)'", found)
    ]
    assert sorted(shown) == sorted(c["id"] for c in json.loads(watch.checks()))
