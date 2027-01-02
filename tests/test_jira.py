"""The whole run against the fake Jira, with the failures that are hard to get right."""

import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import PAGE

from portfolio_watch import checks
from portfolio_watch.http import NetworkError, Response
from portfolio_watch.incidents import FAILURES, KEEP_FIXED, KEEP_WAITING, forget_old
from portfolio_watch.jira import document
from portfolio_watch.store import LocalStore

SOURCE = Path(checks.__file__)
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)


def break_page(world):
    world.web.answers[PAGE] = Response(404)


def fix_page(world):
    world.web.answers.clear()


def test_one_failure_from_start_to_closed_and_a_new_one_later(world):
    break_page(world)
    world.run()
    assert list(world.issues) == ["PW-1"]
    assert "HTTP 404" in str(world.issues["PW-1"]["description"])
    assert "Runbook: page answers with an error" in str(world.issues["PW-1"]["description"])

    world.run()
    world.run()
    assert len(world.comments("PW-1")) == 2
    assert "Still failing" in world.comments("PW-1")[0]

    fix_page(world)
    world.run()
    assert "Working again" in world.comments("PW-1")[-1]
    assert world.issues["PW-1"]["status"] == "done"

    world.run()
    assert len(world.comments("PW-1")) == 3

    break_page(world)
    world.run()
    assert list(world.issues) == ["PW-1", "PW-2"]
    assert world.issues["PW-1"]["status"] == "done"


def test_short_outage_gives_no_issue(world):
    world.web.queue[PAGE] = [NetworkError("timeout"), NetworkError("timeout")]
    world.run()
    assert world.issues == {}


def test_two_different_failures_give_two_issues(world):
    break_page(world)
    world.web.set_tests("alpha", ("push", "failure"))
    world.run()
    assert len(world.issues) == 2


def test_several_runs_on_one_day_give_one_comment(world):
    break_page(world)
    world.run()
    world.run()
    world.run(after=HOUR)
    assert len(world.comments("PW-1")) == 1


def test_lost_answer_when_search_already_knows_the_issue(world):
    break_page(world)
    world.atlassian.lose_answer_to = [("POST", "/issue")]
    assert world.run().problems == []
    world.run()
    assert list(world.issues) == ["PW-1"]


def test_lost_answer_when_search_is_behind(world):
    break_page(world)
    world.atlassian.lose_answer_to = [("POST", "/issue")]
    world.atlassian.search_is_behind = True
    assert world.run().problems

    # A second run minutes later still cannot see it, and must not create another one.
    world.run(after=5 * MINUTE)
    assert list(world.issues) == ["PW-1"]

    world.atlassian.search_is_behind = False
    assert world.run().problems == []
    assert list(world.issues) == ["PW-1"]
    assert len(world.comments("PW-1")) == 1


def test_request_that_never_arrived_is_sent_again(world):
    break_page(world)
    world.atlassian.down = {"jira"}
    world.run()
    assert world.issues == {}
    world.atlassian.down = set()
    world.run()
    assert list(world.issues) == ["PW-1"]


def test_crash_right_after_jira_created_the_issue(world):
    class Crash(BaseException):
        pass

    class CrashingStore(LocalStore):
        """Dies on the save that would have recorded the issue number."""

        def save_state(self, state):
            if any(i["issue"] for i in state["incidents"]):
                raise Crash
            super().save_state(state)

    break_page(world)
    with pytest.raises(Crash):
        world.run(store=CrashingStore(world.folder))
    assert list(world.issues) == ["PW-1"]
    world.run()
    assert list(world.issues) == ["PW-1"]


def test_lost_answer_to_a_comment_gives_one_comment(world):
    break_page(world)
    world.run()
    world.atlassian.lose_answer_to = [("POST", "/comment")]
    assert world.run().problems
    world.run()
    dates = [c for c in world.comments("PW-1") if "2030-01-03" in c]
    assert len(dates) == 1
    assert len(world.comments("PW-1")) == 2


def test_lost_answer_to_closing(world):
    break_page(world)
    world.run()
    fix_page(world)
    world.atlassian.lose_answer_to = [("POST", "/transitions")]
    world.run()
    assert world.run().problems == []
    assert world.issues["PW-1"]["status"] == "done"
    assert len(world.comments("PW-1")) == 1


def test_jira_down_through_a_whole_failure(world):
    world.atlassian.down = {"jira"}
    break_page(world)
    world.run()
    world.run()
    fix_page(world)
    assert world.run().problems
    assert len(world.store.load_runs()) == 3

    world.atlassian.down = set()
    assert world.run().problems == []
    assert list(world.issues) == ["PW-1"]
    assert world.issues["PW-1"]["status"] == "done"
    texts = world.comments("PW-1")
    assert "Still failing on 2030-01-03" in texts[0]
    assert "Working again on 2030-01-04" in texts[1]


def test_two_runs_at_the_same_time(world):
    break_page(world)
    inner = []

    def start_another(seconds):
        inner.append(world.run(after=MINUTE))

    world.slept = type("Sleep", (), {"append": staticmethod(start_another)})
    world.run()
    assert inner and not any(summary.started for summary in inner)
    assert list(world.issues) == ["PW-1"]


def test_lock_from_a_crashed_run_expires(world):
    assert world.store.acquire_lock(world.now)
    assert not world.run(after=MINUTE).started
    assert world.run(after=HOUR).started


def test_lost_state_continues_on_the_open_issue(world):
    break_page(world)
    world.run()
    (world.folder / "state.json").unlink()
    world.run()
    assert list(world.issues) == ["PW-1"]


def test_failed_check_neither_opens_nor_closes_a_project_issue(world):
    break_page(world)
    world.run()
    world.web.offline = True
    world.run()
    assert world.issues["PW-1"]["status"] != "done"
    assert world.comments("PW-1") == []


def test_checks_failing_two_runs_in_a_row_give_one_issue_about_the_monitoring(world):
    world.web.offline = True
    world.run()
    assert world.issues == {}
    world.run()
    world.run()
    assert [i["summary"] for i in world.issues.values()] == ["Portfolio Watch cannot check"]
    world.web.offline = False
    world.run()
    assert world.issues["PW-1"]["status"] == "done"


def test_deleted_issue_is_not_made_again(world):
    break_page(world)
    world.run()
    del world.issues["PW-1"]
    world.run()
    fix_page(world)
    assert world.run().problems == []
    assert world.issues == {}
    page = world.atlassian.page("Portfolio status")["body"]["storage"]["value"]
    assert "PW-1, deleted in Jira" in page
    assert "atlassian.test/PW-1" not in page


def test_issue_closed_by_hand_is_left_closed(world):
    break_page(world)
    world.run()
    world.issues["PW-1"]["status"] = "done"
    fix_page(world)
    assert world.run().problems == []
    assert "/transitions" not in str(world.atlassian.calls)


def test_removed_project_closes_its_issue(world):
    world.web.set_tests("beta", ("push", "failure"))
    world.run()
    world.config = type(world.config)(
        "someone", world.config.control_urls, world.config.projects[:1]
    )
    world.run()
    assert world.issues["PW-1"]["status"] == "done"
    assert "removed" in world.comments("PW-1")[0]


def test_a_closed_site_is_not_mistaken_for_a_deleted_issue(world):
    break_page(world)
    world.run()
    world.atlassian.site_gone = True
    assert any("/issue/PW-1" in problem for problem in world.run().problems)
    world.atlassian.site_gone = False
    fix_page(world)
    world.run()
    assert world.issues["PW-1"]["status"] == "done"
    assert len(world.comments("PW-1")) == 2  # the day that could not be sent, and the repair


def test_the_state_does_not_grow_forever(world):
    for _ in range(3):
        break_page(world)
        world.run()
        fix_page(world)
        world.run()
    state = world.store.load_state()
    state["incidents"] = [dict(i) for i in state["incidents"] for _ in range(KEEP_FIXED)]
    state["incidents"][0]["pending"] = [{"op": "close"}]
    world.store.save_state(state)
    world.run()
    left = world.store.load_state()["incidents"]
    assert KEEP_FIXED <= len(left) <= KEEP_FIXED + 1


def test_what_jira_has_not_received_is_never_forgotten():
    waiting = {"key": "a", "resolved_at": "x", "pending": [{"op": "close"}]}
    ongoing = {"key": "monitor", "resolved_at": None, "pending": []}
    fixed = [{"key": "b", "resolved_at": "x", "pending": [], "n": n} for n in range(KEEP_FIXED + 9)]
    kept = forget_old([waiting, ongoing, *fixed])
    assert kept == [waiting, ongoing, *fixed[9:]]


def test_every_failure_has_plain_words_and_a_runbook():
    found = set(re.findall(r'"((?:page|ci)_[a-z_]+|monitor_blind)"', SOURCE.read_text("utf-8")))
    assert found | {"monitor_blind"} == set(FAILURES)
    assert {path.stem for path in (SOURCE.parent / "runbooks").glob("*.html")} == set(FAILURES)


def test_a_failure_that_changes_while_jira_is_down_is_told_in_the_right_order(world):
    world.web.answers[PAGE] = Response(404)
    world.atlassian.down = {"jira"}
    world.run()
    world.web.answers[PAGE] = Response(200, b"something else")
    world.run()
    world.atlassian.down = set()
    world.run(after=timedelta(hours=1))
    (issue,) = world.issues.values()
    assert issue["summary"] == "alpha/page/home: page answers with an error"
    assert "HTTP 404" in str(issue["description"])
    assert "page has the wrong content" in str(issue["comments"][0])


def test_a_failure_that_changes_the_same_day_gives_a_comment(world):
    world.web.answers[PAGE] = Response(404)
    world.run()
    world.web.answers[PAGE] = Response(200, b"something else")
    world.run(after=timedelta(hours=1))
    world.run(after=timedelta(hours=1))
    (key,) = world.issues
    assert len(world.comments(key)) == 1
    assert "page has the wrong content" in world.comments(key)[0]


@pytest.mark.parametrize("first_ever", [True, False])
def test_a_failure_saved_right_before_a_crash_is_not_overlooked(world, first_ever):
    class Crash(BaseException):
        pass

    class CrashingStore(LocalStore):
        """Dies after the result is saved, and before anything is decided about it."""

        saved = False

        def save_run(self, run):
            super().save_run(run)
            self.saved = True

        def load_runs(self, *limit):
            if self.saved:
                raise Crash
            return super().load_runs(*limit)

        def load_state(self):
            if self.saved:
                raise Crash
            return super().load_state()

    if not first_ever:
        world.run()
    break_page(world)
    with pytest.raises(Crash):
        world.run(store=CrashingStore(world.folder))
    failed_on = f"{world.now:%Y-%m-%d}"
    fix_page(world)
    world.run()
    (issue,) = world.issues.values()
    assert f"First seen {failed_on}" in str(issue["description"])
    assert issue["status"] == "done"
    world.run()
    assert len(world.issues) == 1


def test_old_runs_are_not_reported_when_the_state_is_from_an_older_version(world):
    break_page(world)
    world.run()
    fix_page(world)
    world.run()
    state = world.store.load_state()
    del state["last_run_id"]
    world.store.save_state(state)
    world.run()
    assert list(world.issues) == ["PW-1"]


def test_a_short_outage_at_jira_is_over_in_the_same_run(world):
    world.config = replace(world.config, delivery_retry_seconds=(30,))
    break_page(world)
    world.atlassian.down = {"jira", "confluence"}
    world.slept = type("Sleep", (), {"append": lambda _, s: world.atlassian.down.clear()})()
    assert world.run().problems == []
    assert list(world.issues) == ["PW-1"]


def test_a_second_attempt_never_makes_a_second_issue(world):
    world.config = replace(world.config, delivery_retry_seconds=(30, 30))
    break_page(world)
    world.atlassian.lose_answer_to = [("POST", "/issue")]
    world.atlassian.search_is_behind = True
    assert "waiting to see if the issue exists" in world.run().problems[0]
    assert list(world.issues) == ["PW-1"]


def test_an_expired_key_is_not_tried_again(world):
    world.config = replace(world.config, delivery_retry_seconds=(30,))
    atlassian, world.atlassian = world.atlassian, lambda *request: Response(401)
    assert world.run().problems
    assert world.slept == []
    world.atlassian = atlassian


@pytest.mark.parametrize("state_lost", [True, False])
def test_an_issue_that_is_found_again_gets_no_extra_comment_about_the_runbook(world, state_lost):
    break_page(world)
    if state_lost:
        world.run()
        (world.folder / "state.json").unlink()
    else:
        world.atlassian.lose_answer_to = [("POST", "/issue")]
        world.atlassian.search_is_behind = True
        world.run()
        world.atlassian.search_is_behind = False
    world.run()
    world.run()
    assert list(world.issues) == ["PW-1"]
    assert "is ready" not in "".join(world.comments("PW-1"))


def test_months_without_jira_do_not_fill_the_state(world):
    break_page(world)
    world.run()
    world.atlassian.down = {"jira"}
    for _ in range(KEEP_WAITING + 20):
        world.run()
    (incident,) = world.store.load_state()["incidents"]
    assert len(incident["pending"]) <= KEEP_WAITING + 1
    assert len(incident["noted"]) == 1
    fix_page(world)
    world.atlassian.down = set()
    world.run()
    assert world.issues["PW-1"]["status"] == "done"
    assert "Working again" in world.comments("PW-1")[-1]


def test_a_state_that_gets_too_large_is_reported(world, monkeypatch):
    monkeypatch.setattr("portfolio_watch.run.STATE_WARNING", 100)
    assert "only room for 400" in world.run().problems[0]


def test_an_issue_closed_by_hand_gets_comments_but_stays_closed(world):
    break_page(world)
    world.run()
    world.issues["PW-1"]["status"] = "done"
    world.run()
    assert list(world.issues) == ["PW-1"]
    assert world.issues["PW-1"]["status"] == "done"
    assert len(world.comments("PW-1")) == 1


def test_jira_never_gets_an_empty_text():
    assert len(document("", "a", ("", "https://a.test/"))["content"]) == 1
