import hashlib
import re

import pytest
from conftest import PAGE

from portfolio_watch.confluence import (
    END,
    NOTES,
    OUR_MACROS,
    RUNBOOKS,
    START,
    STATUS_TITLE,
    is_well_formed,
    managed_part,
    visible_text,
)
from portfolio_watch.http import Response

MINE = "<p>My own words &amp; caf&eacute;</p>"


def body(world, title=STATUS_TITLE):
    return world.atlassian.page(title)["body"]["storage"]["value"]


def test_page_is_created_once_and_updated(world):
    world.run()
    assert "100%, 1 day" in body(world)
    world.run()
    assert "100%, 2 days" in body(world)
    assert "100%, 1 day<" not in body(world)
    assert len(world.atlassian.data["pages"]) == 1 + len(RUNBOOKS)


def test_text_outside_the_markers_is_untouched(world):
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: MINE + b.replace(NOTES, NOTES + MINE))
    world.run()
    assert body(world).startswith(MINE)
    assert body(world).endswith(NOTES + MINE)
    assert "Kept from" not in body(world)


def test_text_written_between_the_markers_is_kept(world):
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: b.replace("<h2>Open incidents</h2>", MINE))
    world.run()
    world.run()
    assert body(world).count(MINE) == 1
    assert body(world).index(MINE) > body(world).index(END)
    assert body(world).count("Kept from a manual edit") == 1


def test_markup_changed_by_the_editor_is_not_mistaken_for_text(world):
    """What the real editor did to a real page: added ids and swapped the badge parameters."""
    world.run()
    swapped = re.compile(
        r'(<ac:parameter ac:name="colour">\w+</ac:parameter>)'
        r'(<ac:parameter ac:name="title">[\w ]+</ac:parameter>)'
    )
    assert swapped.search(body(world))
    world.atlassian.edit_page(STATUS_TITLE, lambda b: swapped.sub(r"\2\1", b))
    world.atlassian.edit_page(
        STATUS_TITLE,
        lambda b: b.replace("<p>", '<p local-id="1">').replace(
            '"anchor"', '"anchor" ac:local-id="2"'
        ),
    )
    world.run()
    assert "Kept from" not in body(world)
    assert ", 2 days" in body(world)


@pytest.mark.parametrize("gone", [START, END])
def test_damaged_markers_stop_the_update(world, gone):
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: b.replace(gone, "oops"))
    before = body(world)
    assert "damaged" in world.run().problems[0]
    assert body(world) == before


def test_existing_page_with_the_same_title_is_added_to(world):
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: MINE)
    world.run()
    assert body(world).startswith(MINE)
    assert "Last check" in body(world)


def test_someone_saves_while_we_update(world):
    world.run()
    world.atlassian.before_put = lambda: world.atlassian.edit_page(STATUS_TITLE, lambda b: b + MINE)
    assert world.run().problems == []
    assert body(world).endswith(MINE)
    assert ", 2 days" in body(world)


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_lost_answer_does_not_look_like_a_manual_edit(world, method):
    if method == "PUT":
        world.run()
        page_id = world.atlassian.page(STATUS_TITLE)["id"]
        world.atlassian.lose_answer_to = [("PUT", page_id)]
        assert world.run().problems
    else:
        # Every page is created, but not one of the answers arrives.
        world.atlassian.lose_answer_to = [("POST", "/pages")] * (1 + len(RUNBOOKS))
        while world.atlassian.lose_answer_to:
            assert world.run().problems
    assert world.run().problems == []
    assert "Kept from" not in body(world)
    assert len(world.atlassian.data["pages"]) == 1 + len(RUNBOOKS)


def test_renamed_page_is_still_found(world):
    world.run()
    world.atlassian.page(STATUS_TITLE)["title"] = "My portfolio"
    world.run()
    assert world.atlassian.page(STATUS_TITLE) is None
    assert ", 2 days" in body(world, "My portfolio")


def test_runbooks_are_never_changed(world):
    title = RUNBOOKS["ci_red"]
    world.run()
    world.atlassian.edit_page(title, lambda b: MINE)
    world.run()
    (world.folder / "state.json").unlink()
    world.run()
    assert body(world, title) == MINE


def test_confluence_down_still_gives_an_issue_and_the_link_comes_later(world):
    world.web.answers[PAGE] = Response(404)
    world.atlassian.down = {"confluence"}
    assert world.run().problems
    assert "Runbook" not in str(world.issues["PW-1"]["description"])
    assert len(world.store.load_runs()) == 1

    world.atlassian.down = set()
    assert world.run().problems == []
    assert "The runbook for this failure is ready" in "".join(world.comments("PW-1"))
    assert ", 2 days" in body(world)


def test_text_from_a_website_cannot_break_the_page(world):
    world.web.answers["/alpha/actions/"] = Response(
        200,
        b'{"workflow_runs":[{"event":"push","conclusion":"failure","html_url":"<b>&\\"x"}]}',
    )
    assert world.run().problems == []
    assert "&lt;b&gt;" in body(world)
    assert is_well_formed(body(world))


def test_the_page_shows_first_what_matters(world):
    world.run()
    assert 'ac:name="tip"' in body(world)
    assert "3 of 3 checks OK." in visible_text(body(world))

    world.web.answers[PAGE] = Response(404)
    world.web.answers["/beta/actions/"] = Response(403)
    world.run()
    text = visible_text(body(world))
    assert 'ac:name="warning"' in body(world)
    assert "1 of 3 checks OK. 1 down. 1 could not be checked." in text
    assert "Could not be checked What Why beta/tests GitHub API: HTTP 403" in text
    # One row per project, and each check keeps its own number of days
    assert "alpha OK tests 100%, 2 days DOWN home 50%, 2 days" in text
    assert "beta NOT CHECKED tests 100%, 1 day" in text


@pytest.mark.parametrize(
    "mine",
    [
        '<ac:image><ri:attachment ri:filename="x.png" /></ac:image>',
        '<ac:structured-macro ac:name="code"><ac:plain-text-body><![CDATA[a < b]]>'
        "</ac:plain-text-body></ac:structured-macro>",
        '<ac:structured-macro ac:name="toc" />',
    ],
)
def test_a_picture_or_a_macro_between_the_markers_is_kept(world, mine):
    world.run()
    world.atlassian.edit_page(
        STATUS_TITLE, lambda b: b.replace("<h2>Projects", mine + "<h2>Projects")
    )
    world.run()
    world.run()
    assert body(world).count(mine) == 1
    assert body(world).index(mine) > body(world).index(END)


def test_a_changed_link_between_the_markers_is_kept(world):
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: b.replace(PAGE, "https://mine.test/"))
    world.run()
    assert "https://mine.test/" in body(world)


def test_an_id_on_the_colour_is_not_mistaken_for_text(world):
    world.run()
    world.atlassian.edit_page(
        STATUS_TITLE, lambda b: b.replace('ac:name="colour"', 'ac:local-id="3" ac:name="colour"')
    )
    world.run()
    assert "Kept from" not in body(world)


def test_a_page_from_the_first_version_is_recognised(world):
    world.run()
    section = body(world)[slice(*managed_part(body(world)))]
    state = world.store.load_state()
    state["status_page"]["known"] = [hashlib.sha256(visible_text(section).encode()).hexdigest()]
    world.store.save_state(state)
    world.run()
    assert "Kept from" not in body(world)
    assert world.store.load_state()["status_page"]["known"][0].startswith("2:")


@pytest.mark.parametrize("trouble", ["no answer", "no markers"])
def test_a_page_that_cannot_be_read_back_is_still_updated(world, trouble):
    world.run()
    original, updated = world.atlassian, []

    def atlassian(method, url, headers, data):
        answer = original(method, url, headers, data)
        if updated and method == "GET" and "/pages/" in url:
            if trouble == "no answer":
                return Response(500)
            return Response(200, answer.body.replace(b"portfolio-watch-", b"gone-"))
        updated.extend([1] if method == "PUT" else [])
        return answer

    world.atlassian = atlassian
    summary = world.run()
    world.atlassian = original
    assert summary.problems == []
    assert world.run().problems == []
    assert ", 3 days" in body(world) and "Kept from" not in body(world)


def test_a_macro_with_its_own_names_does_not_stop_the_update(world):
    mine = '<at:var at:name="x" /><p xml:lang="en">hi</p>'
    world.run()
    world.atlassian.edit_page(STATUS_TITLE, lambda b: b + mine)
    assert world.run().problems == []
    assert body(world).endswith(mine)


def test_every_box_the_program_makes_is_known_as_its_own(world):
    world.web.answers[PAGE] = Response(404)
    world.run()
    made = set(re.findall(r'<ac:structured-macro ac:name="([^"]+)"', body(world)))
    assert made and made <= OUR_MACROS
