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
    max_test_age_days: int = 0

    def check_ids(self) -> list[str]:
        tests = [f"{self.name}/tests"] if self.workflow else []
        return [f"{self.name}/page/{page.id}" for page in self.pages] + tests


@dataclass(frozen=True)
class Config:
    owner: str
    control_urls: tuple[str, ...]
    projects: tuple[Project, ...]
    retry_delays_seconds: tuple[int, ...] = field(default=(30, 90))
    unknown_runs_before_issue: int = 2
    delivery_retry_seconds: tuple[int, ...] = field(default=(30,))


def slug(key: str) -> str:
    """A check id as part of a Jira label."""
    return key.replace("/", "-")


def load_config(path: Path) -> Config:
    """Read projects.toml. A misspelled or missing key stops the run instead of being ignored."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    projects = []
    for entry in raw.get("projects", []):
        pages = tuple(Page(**page) for page in entry.pop("pages", []))
        projects.append(Project(**entry, pages=pages))
    settings = raw["settings"]
    for name in ("retry_delays_seconds", "delivery_retry_seconds", "control_urls"):
        if name in settings:
            settings[name] = tuple(settings[name])
    config = Config(**settings, projects=tuple(projects))

    if not config.projects:
        # An empty list would look like every project was removed, and close every open issue.
        raise ValueError("there are no projects to check")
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
            if not re.fullmatch(r"[\w.-]+", name, re.ASCII):  # it becomes a Jira label and a search
                raise ValueError(f"{name}: use only letters, numbers, dots, dashes and _")
        for page in project.pages:
            if not page.url.startswith("https://") or not page.must_contain:
                raise ValueError(f"{project.name}: a page needs an https url and must_contain")
        if project.workflow and not re.fullmatch(r"[\w.-]+\.ya?ml", project.workflow, re.ASCII):
            raise ValueError(f"{project.name}: workflow must be the name of a .yml file")
        if not re.fullmatch(r"[\w./-]+", project.branch, re.ASCII):
            raise ValueError(f"{project.name}: the branch name is not valid")
        if project.max_test_age_days < 0:
            raise ValueError(f"{project.name}: max_test_age_days cannot be negative")
    labels = [slug(check) for project in config.projects for check in project.check_ids()]
    if len(set(labels)) != len(labels):
        raise ValueError("two checks would share a Jira label. Rename a project or a page")
    if not config.control_urls or not all(u.startswith("https://") for u in config.control_urls):
        raise ValueError("control_urls needs at least one https address")
    if config.unknown_runs_before_issue < 1:
        raise ValueError("unknown_runs_before_issue must be 1 or more")
    if any(s < 0 for s in config.retry_delays_seconds + config.delivery_retry_seconds):
        raise ValueError("a waiting time cannot be negative")
    return config
