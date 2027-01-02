"""The connection to a real Atlassian site, for runs from a PC.

Everything, also the site address, is kept in the operating system's own encrypted key store
(Windows Credential Manager, macOS Keychain). It is never written to a file or printed.
"""

import base64
import getpass
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields

from .atlassian import Api, AtlassianError
from .confluence import Confluence
from .http import NetworkError, Transport
from .jira import Jira
from .run import Links

SERVICE = "portfolio-watch"
GATEWAY = "https://api.atlassian.com/ex"  # keys with limited rights only work through this


@dataclass(frozen=True)
class Account:
    site: str = field(repr=False)
    cloud_id: str = field(repr=False)
    email: str = field(repr=False)
    jira_token: str = field(repr=False)
    confluence_token: str = field(repr=False)
    jira_project: str
    confluence_space: str

    def _api(self, http: Transport, product: str, token: str) -> Api:
        login = base64.b64encode(f"{self.email}:{token}".encode()).decode()
        headers = {"Authorization": f"Basic {login}"}
        return Api(http, f"{GATEWAY}/{product}/{self.cloud_id}", headers)

    def jira_api(self, http: Transport) -> Api:
        return self._api(http, "jira", self.jira_token)

    def jira(self, http: Transport) -> Jira:
        return Jira(self.jira_api(http), self.jira_project)

    def confluence(self, http: Transport) -> Confluence:
        api = self._api(http, "confluence", self.confluence_token)
        return Confluence(api, self.confluence_space)

    def links(self) -> Links:
        return Links(
            issue=lambda key: f"https://{self.site}/browse/{key}",
            page=lambda i: f"https://{self.site}/wiki/pages/viewpage.action?pageId={i}",
        )


def _keyring():
    try:
        import keyring
    except ImportError:
        raise SystemExit('Install the key store first: pip install -e ".[local]"') from None
    return keyring


def load() -> Account:
    store = _keyring()
    values = {f.name: store.get_password(SERVICE, f.name) for f in fields(Account)}
    if not all(values.values()):
        raise SystemExit("Not connected yet. Run: portfolio-watch login")
    return Account(**values)


def forget() -> None:
    store = _keyring()
    for item in fields(Account):
        if store.get_password(SERVICE, item.name) is not None:
            store.delete_password(SERVICE, item.name)


def clean_site(text: str) -> str:
    """Accept what people paste: a name, an address or a link to any page on the site."""
    host = re.sub(r"^https?://", "", text.strip().lower()).split("/")[0]
    host = host if "." in host else f"{host}.atlassian.net"
    if not re.fullmatch(r"[a-z0-9-]+\.atlassian\.net", host):
        raise SystemExit("The site must look like name.atlassian.net")
    return host


def _ask_key(ask_secret: Callable[[str], str], product: str, other: str = "") -> str:
    """The field is invisible, so say what was received instead of failing later with a 401."""
    while True:
        key = ask_secret(f"{product} API token (nothing is shown while you paste): ").strip()
        if len(key) < 40 or not key.isascii() or any(c.isspace() for c in key):
            print(f"  That was not a key ({len(key)} characters). Copy it again and paste.")
        elif key == other:
            print("  That was the Jira key once more. Copy the Confluence key and paste.")
        else:
            print(f"  Received a key of {len(key)} characters.")
            return key


def login(
    http: Transport,
    ask: Callable[[str], str] = input,
    ask_secret: Callable[[str], str] = getpass.getpass,
    site: str = "",
    jira_project: str = "PW",
    confluence_space: str = "PW",
) -> Account:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]+", jira_project, re.ASCII):
        raise SystemExit("The Jira key must look like PW")
    if not re.fullmatch(r"~?[A-Za-z0-9]+", confluence_space, re.ASCII):
        raise SystemExit("The Confluence space key must look like PW")
    site = clean_site(site or ask("Site (name.atlassian.net): "))
    # The id is public information about the site, so no key is needed to look it up.
    try:
        answer = http("GET", f"https://{site}/_edge/tenant_info", {}, None)
    except NetworkError:
        raise SystemExit("The site did not answer. Check the name and the connection") from None
    if answer.status != 200:
        raise SystemExit("There is no Atlassian site with that name")
    try:
        cloud_id = json.loads(answer.body)["cloudId"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit("The site gave an answer that could not be read") from None
    email = ask("E-mail of your Atlassian account: ").strip()
    if not email:
        raise SystemExit("The e-mail was left empty. Nothing was saved")
    jira_token = _ask_key(ask_secret, "Jira")
    account = Account(
        site=site,
        cloud_id=cloud_id,
        email=email,
        jira_project=jira_project,
        confluence_space=confluence_space,
        jira_token=jira_token,
        confluence_token=_ask_key(ask_secret, "Confluence", other=jira_token),
    )
    if not all(asdict(account).values()):
        raise SystemExit("Something was left empty. Nothing was saved")
    store = _keyring()
    for name, value in asdict(account).items():
        store.set_password(SERVICE, name, value)
    return account


def check_access(account: Account, http: Transport) -> list[tuple[bool, str]]:
    """Read-only questions that show whether a real run will work. Changes nothing."""
    answers = []

    def ask(name: str, question: Callable[[], str | None]) -> None:
        try:
            problem = question()
        except AtlassianError as error:
            problem = str(error)
        answers.append((not problem, f"{name}: {problem}" if problem else name))

    def workflow() -> str | None:
        path = f"/rest/api/3/project/{account.jira_project}/statuses"
        types = account.jira_api(http).call("GET", path)
        task = next((t for t in types if t["name"] == account.jira(http).issue_type), None)
        if task is None:
            return "there is no work type called Task. Set the Jira language to English"
        if not any(s["statusCategory"]["key"] == "done" for s in task["statuses"]):
            return "Task has no status in the Done category"
        return None

    def search() -> None:
        account.jira(http).find("portfolio-watch")

    def pages() -> None:
        account.confluence(http).find("Portfolio status")

    ask("Jira: the project exists and an issue can be closed", workflow)
    ask("Jira: search", search)
    ask("Confluence: the space can be read", pages)
    return answers
