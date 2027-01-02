"""Confluence Cloud REST v2: runbooks and one status page.

Rule: text a person wrote is never overwritten.
- Runbooks are created once. After that they belong to the reader and are never changed.
- On the status page we only replace what is between our two markers. If someone wrote
  between them, that version is moved below the markers instead of being replaced.
"""

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from importlib.resources import files
from urllib.parse import quote

from .atlassian import Api, AtlassianError
from .incidents import FAILURES

RUNBOOKS = {kind: f"Runbook: {text}" for kind, text in FAILURES.items()}
STATUS_TITLE = "Portfolio status"
NOTES = "<h2>My notes</h2><p>Write here. Portfolio Watch never changes this part.</p>"


def _marker(name: str) -> str:
    return (
        '<p><ac:structured-macro ac:name="anchor"><ac:parameter ac:name="">'
        f"{name}</ac:parameter></ac:structured-macro></p>"
    )


def _marker_pattern(name: str) -> re.Pattern:
    macro = (
        r'<ac:structured-macro\b[^>]*\bac:name="anchor"[^>]*>\s*<ac:parameter\b[^>]*>\s*'
        rf"{name}\s*</ac:parameter>\s*</ac:structured-macro>"
    )
    return re.compile(rf"<p\b[^>]*>\s*{macro}\s*</p>|{macro}")


START, END = "portfolio-watch-start", "portfolio-watch-end"


class PageProblem(Exception):
    """The page is not in a state where we can update it without risking someone's text."""


COLOUR = re.compile(r'<ac:parameter\b[^>]*\bac:name="colour"[^>]*>[^<]*</ac:parameter>')
CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
TAG = re.compile(r"<([\w:-]+)([^>]*)>")
ATTRIBUTE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
# What a person can add or change without changing a word: links, pictures, mentions.
MEANING = {"href", "src", "ri:filename", "ri:value", "ri:content-title", "ri:account-id"}
# The editor can swap one kind of box for another, so the kinds we use ourselves do not count.
OUR_MACROS = {"status", "anchor", "tip", "note", "info", "warning", "panel"}


def visible_text(storage: str) -> str:
    # The colour of a status badge is not text, and the editor moves it when a page is saved.
    storage = COLOUR.sub("", storage)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", storage)).split())


def written(storage: str) -> str:
    """The text, and everything else that a person would miss if it was gone."""
    storage = CDATA.sub(lambda m: html.escape(m[1]), storage)
    marks = []
    for tag, attributes in TAG.findall(storage):
        for name, double, single in ATTRIBUTE.findall(attributes):
            value = html.unescape(double or single)
            macro = tag == "ac:structured-macro" and name == "ac:name" and value not in OUR_MACROS
            if macro or name in MEANING:
                marks.append(f"{name}={value}")
    return "\n".join([visible_text(storage), *marks]).strip()


def fingerprint(storage: str) -> str:
    return "2:" + hashlib.sha256(written(storage).encode()).hexdigest()


def is_ours(storage: str, known: list[str]) -> bool:
    # The first version only looked at the text, and its fingerprints have no number in front.
    first_version = hashlib.sha256(visible_text(storage).encode()).hexdigest()
    return fingerprint(storage) in known or first_version in known


def is_well_formed(storage: str) -> bool:
    keep = {"amp", "lt", "gt", "quot", "apos"}
    plain = re.sub(
        r"&(\w+);", lambda m: m[0] if m[1] in keep else html.escape(html.unescape(m[0])), storage
    )
    # The names in front of a colon are Confluence's own, and a person's macro can bring new ones.
    found = {"ac", "ri", *re.findall(r"[<\s/]([A-Za-z_][\w.-]*):[A-Za-z_]", plain)}
    names = " ".join(f'xmlns:{name}="{name}"' for name in sorted(found - {"xml", "xmlns"}))
    try:
        ET.fromstring(f"<x {names}>{plain}</x>")  # noqa: S314
    except ET.ParseError:
        return False
    return True


def managed_part(body: str) -> tuple[int, int] | None:
    """Where our section starts and ends, or None if the page has no markers at all."""
    starts = list(_marker_pattern(START).finditer(body))
    ends = list(_marker_pattern(END).finditer(body))
    if not starts and not ends and START not in body and END not in body:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0].end() > ends[0].start():
        raise PageProblem("The markers on the status page are damaged. The page was not changed")
    return starts[0].end(), ends[0].start()


def merge(body: str, section: str, known: list[str], today: str) -> str:
    """Put `section` between the markers and leave every other character alone."""
    place = managed_part(body)
    if place is None:
        merged = body + _marker(START) + section + _marker(END)
    else:
        start, end = place
        current, after = body[start:end], body[end:]
        kept = ""
        if written(current) and not is_ours(current, known):
            kept = f"<h2>Kept from a manual edit, {today}</h2>{current}"
        marker_end = _marker_pattern(END).match(after).end()
        merged = body[:start] + section + after[:marker_end] + kept + after[marker_end:]
    if not is_well_formed(merged):
        raise PageProblem("The new status page would be invalid. The page was not changed")
    return merged


class Confluence:
    def __init__(self, api: Api, space_key: str):
        self._api = api
        self._space_key = space_key
        self._space_id = ""

    def _space(self) -> str:
        if not self._space_id:
            found = self._api.call("GET", f"/wiki/api/v2/spaces?keys={quote(self._space_key)}")
            if not found["results"]:
                raise AtlassianError("The Confluence space was not found", 404)
            self._space_id = str(found["results"][0]["id"])
        return self._space_id

    def find(self, title: str) -> dict | None:
        path = (
            f"/wiki/api/v2/pages?space-id={self._space()}&title={quote(title)}"
            "&status=current&body-format=storage"
        )
        results = self._api.call("GET", path)["results"]
        return results[0] if results else None

    def get(self, page_id: str) -> dict | None:
        try:
            page = self._api.call("GET", f"/wiki/api/v2/pages/{page_id}?body-format=storage")
        except AtlassianError as error:
            if error.status == 404:
                return None
            raise
        return page if page["status"] == "current" else None

    def create(self, title: str, body: str) -> dict:
        data = {
            "spaceId": self._space(),
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": body},
        }
        return self._api.call("POST", "/wiki/api/v2/pages", data)

    def update(self, page: dict, body: str) -> None:
        data = {
            "id": page["id"],
            "status": "current",
            "title": page["title"],
            "body": {"representation": "storage", "value": body},
            "version": {
                "number": page["version"]["number"] + 1,
                "message": "Updated by Portfolio Watch",
            },
        }
        self._api.call("PUT", f"/wiki/api/v2/pages/{page['id']}", data)


def publish_runbooks(confluence: Confluence, state: dict, page_url: Callable[[str], str]) -> None:
    for kind, title in RUNBOOKS.items():
        if kind in state["runbooks"]:
            continue
        # Titles are unique in a space, so a lost answer can never give two runbooks.
        page = confluence.find(title)
        if page is None:
            text = (files(__package__) / "runbooks" / f"{kind}.html").read_text(encoding="utf-8")
            page = confluence.create(title, text)
        state["runbooks"][kind] = page_url(str(page["id"]))


def _status_page(confluence: Confluence, memory: dict) -> dict | None:
    """By id first, so that the page can be renamed. By title if our state was lost."""
    page = confluence.get(memory["id"]) if memory.get("id") else None
    return page or confluence.find(STATUS_TITLE)


def publish_status(
    confluence: Confluence, state: dict, section: str, today: str, checkpoint: Callable[[], None]
) -> None:
    memory = state["status_page"]
    # Remember the new text before sending it. If the answer is lost, the next run must
    # recognise its own text and not mistake it for something a person wrote.
    memory["known"] = [*memory.get("known", []), fingerprint(section)][-10:]
    checkpoint()
    for attempt in range(2):
        page = _status_page(confluence, memory)
        if page is None:
            page = confluence.create(STATUS_TITLE, _marker(START) + section + _marker(END) + NOTES)
            version = 1
            break
        body = page["body"]["storage"]["value"]
        try:
            confluence.update(page, merge(body, section, memory["known"], today))
            version = page["version"]["number"] + 1
            break
        except AtlassianError as error:
            # 409: someone saved the page after we read it. Read again and merge with theirs.
            if error.status != 409 or attempt:
                raise
    memory["id"] = str(page["id"])
    checkpoint()
    # Confluence may tidy up what we sent, so remember the text it actually stored. If the
    # version is not ours, a person has already edited the page and the text is not ours either.
    # The page is already updated, so if this fails we only keep the fingerprint of what we sent.
    try:
        stored = confluence.get(memory["id"])
        body = stored["body"]["storage"]["value"] if stored else ""
        place = managed_part(body)
    except (AtlassianError, PageProblem):
        return
    if place and stored["version"]["number"] == version:
        memory["known"] = [fingerprint(body[slice(*place)])]
        checkpoint()
