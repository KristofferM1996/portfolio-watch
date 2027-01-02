import base64
import json
import sys
from types import SimpleNamespace

import pytest

from portfolio_watch import account, cli
from portfolio_watch.http import NetworkError, Response

ANSWERS = ["https://Example-Site.atlassian.net/jira/x", "me"]
JIRA_KEY = "jira-secret-" + "a" * 40
WIKI_KEY = "wiki-secret-" + "b" * 40


@pytest.fixture
def vault(monkeypatch):
    """Stands in for the Windows key store, so the tests never touch the real one."""
    saved = {}
    fake = SimpleNamespace(
        get_password=lambda service, name: saved.get(name),
        set_password=lambda service, name, value: saved.__setitem__(name, value),
        delete_password=lambda service, name: saved.pop(name),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return saved


class Site:
    def __init__(self):
        self.requests = []
        self.statuses = [{"name": "Task", "statuses": [{"statusCategory": {"key": "done"}}]}]
        self.jira_status = 200

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, headers))
        if url.endswith("/_edge/tenant_info"):
            return Response(200, b'{"cloudId": "cloud-1"}')
        if "/ex/jira/" in url and self.jira_status != 200:
            return Response(self.jira_status)
        if url.endswith("/statuses"):
            return Response(200, json.dumps(self.statuses).encode())
        if url.endswith("/search/jql"):
            return Response(200, b'{"issues": []}')
        return Response(200, b'{"results": [{"id": "7"}]}')


def connect(site):
    answers, secrets = iter(ANSWERS), iter([JIRA_KEY, WIKI_KEY])
    return account.login(site, lambda _: next(answers), lambda _: next(secrets))


def test_login_saves_everything_in_the_key_store_and_hides_it(vault):
    connection = connect(Site())
    assert account.load() == connection
    assert vault["site"] == "example-site.atlassian.net"
    assert (vault["jira_project"], vault["confluence_space"]) == ("PW", "PW")
    for hidden in ("secret", "example-site", "cloud-1", "email"):
        assert hidden not in repr(connection)


def test_login_command_asks_only_for_what_is_missing_and_tests_the_connection(
    vault, monkeypatch, capsys
):
    site = Site()
    monkeypatch.setattr(cli, "send", site)
    monkeypatch.setattr("builtins.input", lambda _: "me")
    keys = iter([JIRA_KEY, WIKI_KEY])
    monkeypatch.setattr(
        account.login, "__defaults__", (input, lambda _: next(keys), "", "PW", "PW")
    )
    assert cli.main(["login", "--site", "example-site", "--space-key", "WIKI"]) == 0
    assert vault["confluence_space"] == "WIKI"
    output = capsys.readouterr().out
    assert output.count("ok ") == 3
    assert "example-site" not in output


def test_login_asks_again_when_something_else_than_the_key_was_pasted(vault, capsys):
    pasted = iter(
        ["", "& some command that was on the clipboard, long enough", JIRA_KEY, JIRA_KEY, WIKI_KEY]
    )
    connection = account.login(Site(), lambda _: "me", lambda _: next(pasted), site="example-site")
    assert (connection.jira_token, connection.confluence_token) == (JIRA_KEY, WIKI_KEY)
    output = capsys.readouterr().out
    assert output.count("not a key") == 2
    assert "Jira key once more" in output
    assert "secret" not in output and "clipboard" not in output


def test_each_key_only_goes_to_its_own_product(vault):
    site = Site()
    connection = connect(site)
    assert all(good for good, _ in account.check_access(connection, site))
    for method, url, headers in site.requests[1:]:
        product = "jira" if "/ex/jira/cloud-1/" in url else "confluence"
        assert url.startswith(f"https://api.atlassian.com/ex/{product}/cloud-1/")
        sent = base64.b64decode(headers["Authorization"].removeprefix("Basic ")).decode()
        assert sent == ("me:" + JIRA_KEY if product == "jira" else "me:" + WIKI_KEY)
        assert method == "GET" or url.endswith("/search/jql")


def test_access_explains_what_is_wrong(vault):
    site = Site()
    connection = connect(site)
    site.statuses = [{"name": "Oppgave", "statuses": []}]
    assert "no work type called Task" in account.check_access(connection, site)[0][1]
    site.jira_status = 401
    answers = account.check_access(connection, site)
    assert [good for good, _ in answers] == [False, False, True]
    assert "HTTP 401" in answers[0][1]


def test_logout_deletes_everything(vault):
    connect(Site())
    assert cli.main(["logout"]) == 0
    assert vault == {}
    with pytest.raises(SystemExit, match="login"):
        account.load()


@pytest.mark.parametrize("text", ["evil.test", "name.atlassian.net.evil.test", "a b", ""])
def test_wrong_addresses_are_refused(text):
    with pytest.raises(SystemExit):
        account.clean_site(text)


def test_real_run_without_a_connection_stops_before_checking(vault, tmp_path):
    with pytest.raises(SystemExit, match="login"):
        cli.main(["--data", str(tmp_path), "run", "--real"])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("answer", [NetworkError("gaierror"), Response(200, b"<html>")])
def test_login_explains_a_site_that_does_not_answer(vault, answer):
    def site(*request):
        if isinstance(answer, Exception):
            raise answer
        return answer

    with pytest.raises(SystemExit):
        account.login(site, lambda _: "me", lambda _: JIRA_KEY, site="example-site")
    assert vault == {}


def test_login_asks_for_no_keys_when_the_email_is_empty(vault):
    with pytest.raises(SystemExit, match="e-mail"):
        account.login(Site(), lambda _: " ", lambda _: pytest.fail("asked"), site="example-site")


@pytest.mark.parametrize("keys", [{"jira_project": 'PW" OR 1'}, {"confluence_space": "a&b"}])
def test_login_refuses_keys_that_cannot_exist(vault, keys):
    with pytest.raises(SystemExit, match="look like PW"):
        account.login(Site(), lambda _: "me", lambda _: JIRA_KEY, site="example-site", **keys)
