import re

import pytest
from conftest import PAGE

from portfolio_watch.checks import build_checks, run_checks
from portfolio_watch.config import DEFAULT_CONFIG, Config, Page, Project, load_config
from portfolio_watch.fakes import FakeWeb
from portfolio_watch.http import NetworkError, Response


def results(world, delays=(30, 90), config=None, web=None):
    checks = build_checks(config or world.config, web or world.web)
    return {r.check_id: r for r in run_checks(checks, delays, world.slept.append)}


def test_healthy_projects_are_ok_without_waiting(world):
    assert {r.status for r in results(world).values()} == {"ok"}
    assert world.slept == []


def test_short_outage_is_retried_and_ends_ok(world):
    world.web.queue[PAGE] = [NetworkError("timeout"), Response(503)]
    page = results(world)["alpha/page/home"]
    assert (page.status, page.attempts) == ("ok", 3)
    assert world.slept == [30, 90]


def test_only_what_failed_is_repeated(world):
    world.web.queue[PAGE] = [Response(503)]
    results(world)
    assert world.web.calls.count(PAGE) == 2
    assert sum("api.github.com" in url for url in world.web.calls) == 2


@pytest.mark.parametrize(
    ("answer", "status", "kind"),
    [
        (Response(404), "fail", "page_http_error"),
        (Response(500), "fail", "page_http_error"),
        (Response(200, b"something else"), "fail", "page_content_missing"),
        (NetworkError("refused"), "fail", "page_unreachable"),
        (Response(429), "unknown", "rate_limited"),
        (RuntimeError("bug"), "unknown", "check_crashed"),
    ],
)
def test_page_answers(world, answer, status, kind):
    world.web.answers[PAGE] = answer
    page = results(world)["alpha/page/home"]
    assert (page.status, page.kind) == (status, kind)


def test_our_own_network_being_down_is_not_a_broken_project(world):
    world.web.offline = True
    found = results(world)
    assert {r.status for r in found.values()} == {"unknown"}
    assert found["alpha/page/home"].kind == "no_network"


def test_one_control_site_being_down_does_not_hide_a_broken_page(world):
    world.web.answers[PAGE] = NetworkError("refused")
    world.web.answers["https://control.test/"] = NetworkError("bad certificate")
    assert results(world)["alpha/page/home"].kind == "page_unreachable"


@pytest.mark.parametrize(
    ("answer", "status", "kind"),
    [
        (Response(404), "fail", "ci_missing"),
        (Response(401), "unknown", "github_unavailable"),
        (Response(403), "unknown", "github_unavailable"),
        (Response(500), "unknown", "github_unavailable"),
        (Response(200, b"not json"), "unknown", "check_crashed"),
        (NetworkError("timeout"), "unknown", "github_unavailable"),
    ],
)
def test_github_answers(world, answer, status, kind):
    world.web.answers["/alpha/actions/"] = answer
    tests = results(world)["alpha/tests"]
    assert (tests.status, tests.kind) == (status, kind)


@pytest.mark.parametrize(
    ("runs", "status"),
    [
        ([("push", "success"), ("push", "failure")], "ok"),
        ([("push", "failure"), ("push", "success")], "fail"),
        ([("push", "timed_out")], "fail"),
        ([("push", "cancelled"), ("push", "failure")], "fail"),
        ([("push", "cancelled"), ("push", "success")], "ok"),
        ([("pull_request", "failure"), ("push", "success")], "ok"),
        ([("push", "cancelled")], "unknown"),
        ([], "unknown"),
    ],
)
def test_which_run_counts(world, runs, status):
    world.web.set_tests("alpha", *runs)
    assert results(world)["alpha/tests"].status == status


def test_github_rate_limit_is_not_retried(world):
    world.web.answers["/actions/"] = Response(403)
    assert results(world)["alpha/tests"].attempts == 1
    assert world.slept == []


def test_red_tests_are_not_retried(world):
    world.web.set_tests("alpha", ("push", "failure"))
    results(world)
    assert world.slept == []


def react_page(html: bytes):
    page = Page("home", "https://site.test/app/", "<title>App", check_assets=True)
    config = Config(
        "someone", ("https://control.test/",), (Project("app", "tests.yml", pages=(page,)),)
    )
    web = FakeWeb(config)
    web.answers[page.url] = Response(200, html)
    return config, web


def test_page_with_a_missing_script_is_broken(world):
    config, web = react_page(b'<title>App</title><script type="module" src="./assets/a.js">')
    assert results(world, config=config, web=web)["app/page/home"].status == "ok"
    web.answers["https://site.test/app/assets/a.js"] = Response(404)
    page = results(world, config=config, web=web)["app/page/home"]
    assert page.detail == "/app/assets/a.js returned HTTP 404"


def test_page_without_any_script_is_broken_and_other_sites_are_ignored(world):
    config, web = react_page(b'<title>App</title><script src="https://cdn.test/a.js">')
    assert results(world, config=config, web=web)["app/page/home"].kind == "page_content_missing"
    assert "https://cdn.test/a.js" not in web.calls


def test_github_key_is_only_sent_to_github(world):
    run_checks(build_checks(world.config, world.web, "test-key"), ())
    for url, headers in zip(world.web.calls, world.web.headers, strict=True):
        assert ("Authorization" in headers) == url.startswith("https://api.github.com/")


def test_a_script_address_can_have_a_version_in_it(world):
    config, web = react_page(b'<title>App</title><script src="a.js?v=2&amp;x=1"></script>')
    assert results(world, config=config, web=web)["app/page/home"].status == "ok"
    assert "https://site.test/app/a.js?v=2&x=1" in web.calls


def test_a_page_id_that_jira_cannot_use_as_a_label_is_refused(tmp_path):
    text = DEFAULT_CONFIG.read_text("utf-8")
    first = re.search(r'id = "([^"]+)"', text)
    path = tmp_path / "projects.toml"
    path.write_text(text.replace(first[0], 'id = "front page"', 1), encoding="utf-8")
    with pytest.raises(ValueError, match="front page"):
        load_config(path)


def test_a_project_without_tests_on_github_gets_only_its_pages(world):
    page = Page("home", "https://example.com/", "hi")
    config = Config("me", (), (Project("quiet", "", pages=(page,)),))
    assert set(results(world, config=config, web=FakeWeb(config))) == {"quiet/page/home"}


def test_a_project_with_nothing_to_check_is_refused(tmp_path):
    (tmp_path / "bad.toml").write_text(
        """[settings]
owner = "me"
control_urls = []
retry_delays_seconds = []
[[projects]]
name = "empty"
workflow = ""
"""
    )
    with pytest.raises(ValueError, match="nothing to check"):
        load_config(tmp_path / "bad.toml")
