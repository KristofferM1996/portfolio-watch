"""One failure from start to finish, with made-up sites, dates, Jira and Confluence."""

import re
from datetime import UTC, datetime, timedelta

from .atlassian import Api
from .config import Config
from .confluence import STATUS_TITLE, Confluence, visible_text
from .fakes import FakeAtlassian, FakeWeb
from .http import Response
from .jira import Jira
from .run import Links, run_once
from .store import Store

DAYS = [
    ("Everything works", None),
    ("The page returns 404, and the answer from Jira is lost", "lost"),
    ("Still 404, and Jira is down", "jira down"),
    ("Still 404, and Jira is back", None),
    ("The page works again", "fixed"),
]


def run_demo(config: Config, store: Store) -> None:
    project = next(p for p in config.projects if p.pages)
    web, fake = FakeWeb(config), FakeAtlassian()
    api = Api(fake, "https://demo.invalid", {})
    links = Links(lambda key: f"https://demo.invalid/{key}", lambda i: f"https://demo.invalid/{i}")
    now = datetime(2030, 1, 1, 6, 0, tzinfo=UTC)
    print("DEMO DATA. Nothing below was measured. The dates are made up.\n")
    for text, event in DAYS:
        fake.finish_indexing()
        fake.down = {"jira"} if event == "jira down" else set()
        if event == "lost":
            web.answers[project.pages[0].url] = Response(404)
            fake.lose_answer_to = [("POST", "/issue")]
            fake.search_is_behind = True
        elif event == "fixed":
            web.answers.clear()
        else:
            fake.search_is_behind = False
        summary = run_once(
            config,
            web,
            store,
            Jira(api, "DEMO"),
            Confluence(api, "DEMO"),
            links,
            clock=lambda moment=now: moment,
            sleep=lambda _: None,
            demo=True,
        )
        print(f"{now:%Y-%m-%d}  {text}")
        for key, issue in fake.issues.items():
            status = "closed" if issue["status"] == "done" else "open"
            comments = len(issue["comments"])
            print(f"            {key}: {issue['summary']} [{status}, {comments} comments]")
        for problem in summary.problems:
            print(f"            waits for the next run: {problem}")
        now += timedelta(days=1)
    left = sum(issue["status"] != "done" for issue in fake.issues.values())
    page = visible_text(fake.page(STATUS_TITLE)["body"]["storage"]["value"])
    print(f"\nIssues made: {len(fake.issues)}. Still open: {left}.")
    print("Status page: " + re.search(r"DEMO DATA.*?checks OK", page)[0])
