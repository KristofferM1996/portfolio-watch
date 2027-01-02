import argparse
import functools
import getpass
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import account, aws
from .atlassian import Api
from .checks import FAIL, OK, build_checks, run_checks
from .config import DEFAULT_CONFIG, load_config
from .confluence import STATUS_TITLE, Confluence
from .demo import run_demo
from .fakes import FakeAtlassian
from .http import send
from .jira import Jira
from .run import Links, Summary, is_stale, run_once
from .store import LocalStore, write_json


def _print_results(results: list[dict]) -> None:
    for r in results:
        tries = f" (attempt {r['attempts']})" if r["attempts"] > 1 else ""
        print(f"{r['status']:<8}{r['check_id']:<34}{r['kind']} {r['detail']}{tries}".rstrip())
        if r["status"] == OK and r["first_problem"]:
            print(f"        first attempt: {r['first_problem']}")


def _run_fake(args: argparse.Namespace, token: str | None) -> int:
    """Real checks, but Jira and Confluence are files in the data folder."""
    saved = args.data / "fake-atlassian.json"
    fake = FakeAtlassian(json.loads(saved.read_text("utf-8")) if saved.exists() else None)
    api = Api(fake, "https://fake.invalid", {})
    links = Links(lambda key: f"https://fake.invalid/{key}", lambda i: f"https://fake.invalid/{i}")
    summary = _run(args, token, args.data, Jira(api, "FAKE"), Confluence(api, "FAKE"), links)
    if summary.started:
        write_json(saved, fake.data)
        page = fake.page(STATUS_TITLE)
        if page:
            text = page["body"]["storage"]["value"]
            (args.data / "status-page.html").write_text(text, encoding="utf-8")
    print(f"Fake Jira: {len(fake.issues)} issue(s). Files are in {args.data}")
    return 1 if summary.problems else 0


def _run_real(args: argparse.Namespace, token: str | None) -> int:
    """Real checks, real Jira and real Confluence. Has its own folder, so that a fake issue
    is never mistaken for a real one."""
    connection = account.load()
    jira, confluence = connection.jira(send), connection.confluence(send)
    summary = _run(args, token, args.data / "real", jira, confluence, connection.links())
    return 1 if summary.problems else 0


def _run(args, token, folder, jira, confluence, links) -> Summary:
    summary = run_once(
        load_config(args.config),
        send,
        LocalStore(folder),
        jira,
        confluence,
        links,
        clock=lambda: datetime.now(UTC),
        github_token=token,
    )
    _print_results(summary.results)
    for problem in summary.problems:
        print(f"PROBLEM  {problem}", file=sys.stderr)
    return summary


def _aws(args: argparse.Namespace) -> int:
    session = aws.session(args.region)
    if args.command == "aws-keys":
        connection = account.load()
        print("A GitHub token without any rights raises the limit for public data.")
        print("Press Enter to keep the one that is in AWS, or write - to delete it.")
        while True:
            github = getpass.getpass("GitHub token (nothing is shown): ").strip()
            if github in ("", "-") or re.fullmatch(r"(ghp|github_pat)_\w{30,}", github, re.ASCII):
                break
            print(f"  That was not a GitHub token ({len(github)} characters). Try again.")
        ssm = session.client("ssm")
        aws.save_keys(ssm, connection, github.strip("-"))
        if github == "-":
            aws.delete_github_token(ssm)
        in_use = aws.load_keys(ssm)[1]
        which = "the new one" if github else "the one from before"
        answer = f"yes, {which}" if in_use else "no"
        print(f"Saved encrypted in AWS. GitHub token: {answer}")
    elif args.command == "aws-delete-keys":
        print(f"Deleted {aws.delete_keys(session.client('ssm'))} values from AWS.")
    elif args.command == "aws-export":
        runs = aws.copy_history(
            aws.deployed_store(session, args.stack_name), LocalStore(args.folder)
        )
        print(f"Exported {runs} runs to {args.folder}")
    else:
        if not (args.folder / "state.json").exists():
            raise SystemExit(f"There is no state.json in {args.folder}")
        runs = aws.copy_history(
            LocalStore(args.folder), aws.deployed_store(session, args.stack_name)
        )
        print(f"Imported {runs} runs from {args.folder}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portfolio-watch")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--data", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "check",
        help="check the real projects, save nothing. Exit code 1: something is down, "
        "3: something could not be checked",
    )
    run = commands.add_parser("run", help="a full run with a fake Jira and Confluence")
    run.add_argument("--real", action="store_true", help="use the real Jira and Confluence")
    login = commands.add_parser("login", help="connect to Atlassian, keys are stored encrypted")
    login.add_argument("--site", default="", help="name.atlassian.net")
    login.add_argument("--jira-key", default="PW")
    login.add_argument("--space-key", default="PW")
    commands.add_parser("access", help="test the connection without changing anything")
    commands.add_parser("logout", help="delete the keys from this computer")
    commands.add_parser("demo", help="one failure from start to closed issue, with made-up data")
    beat = commands.add_parser("heartbeat", help="exit with 1 if no run has completed recently")
    beat.add_argument("--real", action="store_true", help="look at the runs made with --real")
    beat.add_argument("--max-age-hours", type=float, default=26)
    cloud = argparse.ArgumentParser(add_help=False)
    cloud.add_argument("--region", default=aws.REGION)
    cloud.add_argument("--stack-name", default=aws.STACK)
    add = functools.partial(commands.add_parser, parents=[cloud])
    add("aws-keys", help="copy the keys from this computer to AWS, encrypted")
    add("aws-delete-keys", help="delete the keys from AWS")
    export = add("aws-export", help="copy the whole history from AWS to a folder")
    export.add_argument("folder", type=Path)
    restore = add("aws-import", help="copy a folder to an empty installation")
    restore.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or None

    if args.command == "check":
        config = load_config(args.config)
        results = run_checks(build_checks(config, send, token), config.retry_delays_seconds)
        _print_results([r.as_dict() for r in results])
        found = {r.status for r in results}
        return 1 if FAIL in found else 0 if found == {OK} else 3  # 2 means a wrong command
    if args.command == "run":
        return _run_real(args, token) if args.real else _run_fake(args, token)
    if args.command == "login":
        account.login(
            send, site=args.site, jira_project=args.jira_key, confluence_space=args.space_key
        )
        print("Saved in the encrypted key store. Testing the connection:")
    if args.command in ("login", "access"):
        answers = account.check_access(account.load(), send)
        for good, text in answers:
            print(f"{'ok' if good else 'PROBLEM':<9}{text}")
        return 0 if all(good for good, _ in answers) else 1
    if args.command == "logout":
        account.forget()
        print("The keys are deleted from this computer. Also revoke them at Atlassian.")
        return 0
    if args.command == "demo":
        with tempfile.TemporaryDirectory() as folder:
            run_demo(load_config(args.config), LocalStore(Path(folder)))
        return 0
    if args.command.startswith("aws-"):
        return _aws(args)
    state = LocalStore(args.data / "real" if args.real else args.data).load_state()
    stale = is_stale(state, datetime.now(UTC), timedelta(hours=args.max_age_hours))
    print(f"Last completed run: {state['last_completed_at']}{' - STOPPED' if stale else ''}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
