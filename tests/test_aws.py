"""The AWS parts against moto, which imitates AWS in memory. No account and no network."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import cfnlint.api
import cfnlint.config
import cfnlint.decode
import pytest
from conftest import PAGE
from moto import mock_aws

from portfolio_watch import aws, cli, lambda_handler
from portfolio_watch.account import Account
from portfolio_watch.config import DEFAULT_CONFIG, load_config
from portfolio_watch.fakes import FakeAtlassian, FakeWeb
from portfolio_watch.http import Response
from portfolio_watch.store import LocalStore

TEMPLATE = Path(__file__).parents[1] / "template.yaml"
ACCOUNT = Account("name.atlassian.net", "cloud", "mail", "JIRA-KEY", "WIKI-KEY", "PW", "PW")
IAM_NAME = {"ListObjectsV2": "ListBucket"}  # the rest are named like the API call


@pytest.fixture
def cloud(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", aws.REGION)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("BUCKET", "history")
    monkeypatch.setenv("TABLE", "state")
    with mock_aws():
        boto3.client("s3").create_bucket(
            Bucket="history", CreateBucketConfiguration={"LocationConstraint": aws.REGION}
        )
        boto3.client("dynamodb").create_table(
            TableName="state",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        )
        yield


def new_store() -> aws.AwsStore:
    return aws.AwsStore(boto3.client("s3"), boto3.client("dynamodb"), "history", "state")


@pytest.fixture
def template():
    return cfnlint.decode.decode(str(TEMPLATE))[0]


class Internet:
    """The real project list, with fake sites and a fake Atlassian behind the real addresses."""

    def __init__(self):
        self.web = FakeWeb(load_config(DEFAULT_CONFIG))
        self.atlassian = FakeAtlassian()

    def __call__(self, method, url, headers, body):
        if url.startswith("https://api.atlassian.com/"):
            url = re.sub(r"/ex/\w+/cloud", "", url)
            return self.atlassian(method, url, headers, body)
        return self.web(method, url, headers, body)


def invoke(internet) -> dict:
    return lambda_handler.handler({}, None, http=internet, sleep=lambda seconds: None)


def test_one_failure_from_start_to_closed_issue_with_aws_storage(world, cloud):
    world.web.answers[PAGE] = Response(404)
    world.run(store=new_store())
    world.run(store=new_store())
    assert len(world.issues) == 1
    world.web.answers.clear()
    world.run(store=new_store())
    assert next(iter(world.issues.values()))["status"] == "done"
    runs = new_store().load_runs()
    assert [r["run_id"] for r in runs] == sorted(r["run_id"] for r in runs)
    assert len(runs) == 3
    assert new_store().load_runs(1) == runs[-1:]
    assert new_store().load_runs(0) == []


def test_only_one_run_at_a_time_and_a_crashed_run_does_not_block_forever(world, cloud):
    first, second = new_store(), new_store()
    assert first.acquire_lock(world.now)
    assert not second.acquire_lock(world.now + timedelta(minutes=19))
    assert second.acquire_lock(world.now + timedelta(minutes=20))
    first.release_lock()  # it is late, and must not remove the lock of the second run
    assert not new_store().acquire_lock(world.now + timedelta(minutes=21))
    second.release_lock()
    assert new_store().acquire_lock(world.now + timedelta(minutes=21))


def test_history_can_move_to_a_new_account_and_is_never_mixed(world, cloud, tmp_path):
    world.run(store=new_store())
    world.run(store=new_store())
    before = new_store().load_runs(), new_store().load_state()
    folder = LocalStore(tmp_path / "export")
    assert aws.copy_history(new_store(), folder) == 2
    with pytest.raises(SystemExit):
        aws.copy_history(folder, new_store())
    boto3.client("dynamodb").delete_item(TableName="state", Key={"pk": {"S": "state"}})
    for run in before[0]:
        boto3.client("s3").delete_object(Bucket="history", Key=f"runs/{run['run_id']}.json")
    assert aws.copy_history(folder, new_store()) == 2
    assert (new_store().load_runs(), new_store().load_state()) == before


def test_keys_are_encrypted_and_can_be_deleted(cloud):
    ssm = boto3.client("ssm")
    aws.save_keys(ssm, ACCOUNT, "GITHUB-KEY")
    assert aws.load_keys(ssm) == (ACCOUNT, "GITHUB-KEY")
    assert {p["Type"] for p in ssm.describe_parameters()["Parameters"]} == {"SecureString"}
    assert aws.delete_keys(ssm) == 8
    with pytest.raises(RuntimeError, match="jira_token"):
        aws.load_keys(ssm)


def test_command_copies_keys_without_showing_them(cloud, monkeypatch, capsys):
    monkeypatch.setattr(cli.account, "load", lambda: ACCOUNT)
    monkeypatch.setattr(aws, "session", lambda region: boto3.Session(region_name=region))
    good = "ghp_" + "K" * 36
    pasted = iter(["", "some other text", good, "", "-"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(pasted))
    assert cli.main(["aws-keys"]) == 0
    assert aws.load_keys(boto3.client("ssm")) == (ACCOUNT, None)
    assert cli.main(["aws-keys"]) == 0
    assert aws.load_keys(boto3.client("ssm")) == (ACCOUNT, good)
    assert cli.main(["aws-keys"]) == 0
    assert aws.load_keys(boto3.client("ssm")) == (ACCOUNT, good)
    assert cli.main(["aws-keys"]) == 0
    assert aws.load_keys(boto3.client("ssm")) == (ACCOUNT, None)
    output = capsys.readouterr().out
    told = [line.split("GitHub token: ")[1] for line in output.splitlines() if "token: " in line]
    assert told == ["no", "yes, the new one", "yes, the one from before", "no"]
    assert "not a GitHub token (15 characters)" in output
    assert "KEY" not in output and "KKK" not in output and "some other" not in output


def test_handler_saves_reports_and_shows_no_secrets(cloud, capsys):
    aws.save_keys(boto3.client("ssm"), ACCOUNT, "GITHUB-KEY")
    internet = Internet()
    assert invoke(internet) == {"started": True, "checks": 24, "not_ok": 0, "problems": 0}
    internet.atlassian.down = {"jira", "confluence"}
    internet.web.answers["https://kristofferm1996.github.io/fpl-assistant/"] = Response(404)
    result = invoke(internet)
    assert result["not_ok"] == 1 and result["problems"] > 0
    output = capsys.readouterr().out
    metrics = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert [m["CompletedRuns"] for m in metrics] == [1, 1]
    assert metrics[0]["DeliveryProblems"] == 0 and metrics[1]["DeliveryProblems"] > 0
    assert "KEY" not in output and "atlassian.net" not in output
    assert new_store().load_state()["incidents"][0]["pending"]


def test_a_run_that_did_not_finish_is_not_counted(cloud, capsys):
    aws.save_keys(boto3.client("ssm"), ACCOUNT)
    new_store().acquire_lock(datetime.now(UTC))
    assert invoke(Internet())["started"] is False
    assert "CompletedRuns" not in capsys.readouterr().out
    aws.delete_keys(boto3.client("ssm"))
    with pytest.raises(RuntimeError):
        invoke(Internet())
    assert "CompletedRuns" not in capsys.readouterr().out


def statements(template, role):
    policies = template["Resources"][role]["Properties"]["Policies"]
    return [s for p in policies for s in p["PolicyDocument"]["Statement"]]


def actions(template, role) -> set[str]:
    found = set()
    for statement in statements(template, role):
        value = statement["Action"]
        found |= {value} if isinstance(value, str) else set(value)
    return found


def test_the_role_allows_exactly_the_calls_the_code_makes(template, cloud, monkeypatch):
    used = set()
    original = boto3.client

    def watched(name, *args, **kwargs):
        client = original(name, *args, **kwargs)
        client.meta.events.register(
            "before-call.*.*",
            lambda model, **rest: used.add(f"{name}:{IAM_NAME.get(model.name, model.name)}"),
        )
        return client

    aws.save_keys(boto3.client("ssm"), ACCOUNT)
    monkeypatch.setattr(lambda_handler.boto3, "client", watched)
    invoke(Internet())
    allowed = {a for a in actions(template, "WatchRole") if not a.startswith("logs:")}
    assert used == allowed


def test_no_role_has_a_wildcard(template):
    for role in ("WatchRole", "ScheduleRole", "FabricReader"):
        assert not any("*" in action for action in actions(template, role))
        for statement in statements(template, role):
            resource = statement["Resource"]
            assert resource != "*"
            if "Fn::Sub" in resource:
                assert resource["Fn::Sub"] in (
                    "${History.Arn}/runs/*",
                    "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}"
                    ":parameter/portfolio-watch",
                )


def test_fabric_can_only_read(template):
    found = actions(template, "FabricReader")
    assert found == {"s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"}


def test_silence_sets_off_the_alarm(template):
    resources = template["Resources"]
    stopped = resources["MonitoringStopped"]["Properties"]
    assert stopped["TreatMissingData"] == "breaching"
    assert stopped["EvaluationPeriods"] == 26
    assert stopped["AlarmActions"] == [{"Ref": "Alerts"}]
    sent = json.loads(lambda_handler.metrics_line(0))["_aws"]["CloudWatchMetrics"][0]
    metric = stopped["Metrics"][1]["MetricStat"]["Metric"]
    failed = resources["DeliveryFailed"]["Properties"]
    names = {m["Name"] for m in sent["Metrics"]}
    assert {metric["MetricName"], failed["MetricName"]} == names
    assert metric["Namespace"] == failed["Namespace"] == sent["Namespace"]


def test_history_can_be_brought_back(template):
    resources = template["Resources"]
    assert resources["History"]["Properties"]["VersioningConfiguration"]["Status"] == "Enabled"
    recovery = resources["State"]["Properties"]["PointInTimeRecoverySpecification"]
    assert recovery["PointInTimeRecoveryEnabled"] is True


def test_region_and_stack_can_be_chosen(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(aws, "session", lambda region: asked.append(region))
    monkeypatch.setattr(aws, "deployed_store", lambda session, stack: asked.append(stack))
    monkeypatch.setattr(aws, "copy_history", lambda source, target: 0)
    cli.main(["aws-export", "--region", "eu-north-1", "--stack-name", "mine", str(tmp_path)])
    assert asked == ["eu-north-1", "mine"]


def test_template_is_valid_and_fits_the_code(template):
    config = cfnlint.config.ManualArgs(regions=[aws.REGION])
    assert cfnlint.api.lint(TEMPLATE.read_text("utf-8"), config=config) == []
    timeout = template["Resources"]["Watch"]["Properties"]["Timeout"]
    assert timeout < aws.LOCK_LEASE.total_seconds()
