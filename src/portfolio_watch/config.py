import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).with_name("projects.toml")


@dataclass(frozen=True)
class Page:
    id: str
    url: str
    must_contain: str
    check_assets: bool = False


@dataclass(frozen=True)
class Project:
    name: str
    workflow: str
    branch: str = "main"
    pages: tuple[Page, ...] = ()


@dataclass(frozen=True)
class Config:
    owner: str
    control_urls: tuple[str, ...]
    projects: tuple[Project, ...]
    retry_delays_seconds: tuple[int, ...] = field(default=(30, 90))
    unknown_runs_before_issue: int = 2


def load_config(path: Path) -> Config:
    """Read projects.toml. A misspelled or missing key stops the run instead of being ignored."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    projects = []
    for entry in raw["projects"]:
        pages = tuple(Page(**page) for page in entry.pop("pages", []))
        projects.append(Project(**entry, pages=pages))
    settings = raw["settings"]
    settings["retry_delays_seconds"] = tuple(settings["retry_delays_seconds"])
    settings["control_urls"] = tuple(settings["control_urls"])
    config = Config(**settings, projects=tuple(projects))

    names = [project.name for project in config.projects]
    if len(set(names)) != len(names):
        raise ValueError("a project is listed twice")
    for project in config.projects:
        if not project.workflow and not project.pages:
            raise ValueError(f"{project.name}: nothing to check")
        ids = [page.id for page in project.pages]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{project.name}: two pages share an id")
        for name in (project.name, *ids):
            if not re.fullmatch(r"[\w.-]+", name):  # it becomes a Jira label and a search
                raise ValueError(f"{name}: use only letters, numbers, dots, dashes and _")
        for page in project.pages:
            if not page.url.startswith("https://") or not page.must_contain:
                raise ValueError(f"{project.name}: a page needs an https url and must_contain")
    return config
