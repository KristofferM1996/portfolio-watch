import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from portfolio_watch.atlassian import Api
from portfolio_watch.config import Config, Page, Project
from portfolio_watch.confluence import Confluence
from portfolio_watch.fakes import FakeAtlassian, FakeWeb
from portfolio_watch.jira import Jira
from portfolio_watch.run import Links, run_once
from portfolio_watch.store import LocalStore

PAGE = "https://site.test/alpha/"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


class World:
    """A whole installation with fake surroundings. `run()` is one morning."""

    def __init__(self, folder: Path):
        self.config = Config(
            owner="someone",
            control_urls=("https://control.test/", "https://control2.test/"),
            projects=(
                Project("alpha", "tests.yml", pages=(Page("home", PAGE, "Welcome"),)),
                Project("beta", "tests.yml"),
            ),
            # One attempt, so that a test can look at what is left for the next run.
            delivery_retry_seconds=(),
        )
        self.web = FakeWeb(self.config)
        self.atlassian = FakeAtlassian()
        self.folder = folder
        self.store = LocalStore(folder)
        self.now = datetime(2030, 1, 1, 6, tzinfo=UTC)
        self.slept: list[float] = []

    def run(self, after: timedelta = timedelta(days=1), store=None):
        self.now += after
        api = Api(self.atlassian, "https://atlassian.test", {})
        return run_once(
            self.config,
            self.web,
            store or self.store,
            Jira(api, "PW"),
            Confluence(api, "PW"),
            Links(lambda k: f"https://atlassian.test/{k}", lambda i: f"https://atlassian.test/{i}"),
            clock=lambda: self.now,
            sleep=self.slept.append,
        )

    @property
    def issues(self) -> dict:
        return self.atlassian.issues

    def comments(self, key: str) -> list[str]:
        return [str(body) for body in self.issues[key]["comments"]]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "data")
