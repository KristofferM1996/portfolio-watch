"""What AWS Lambda runs every morning."""

import json
import os
import time
from datetime import UTC, datetime

import boto3

from .aws import AwsStore, load_keys
from .config import DEFAULT_CONFIG, load_config
from .http import send
from .run import run_once


def metrics_line(problems: int) -> str:
    """CloudWatch turns a log line in this format into numbers that the alarms can watch."""
    names = ("CompletedRuns", "DeliveryProblems")
    return json.dumps(
        {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": "PortfolioWatch",
                        "Dimensions": [[]],
                        "Metrics": [{"Name": name, "Unit": "Count"} for name in names],
                    }
                ],
            },
            "CompletedRuns": 1,
            "DeliveryProblems": problems,
        }
    )


def handler(event, context, http=send, sleep=time.sleep) -> dict:
    account, github_token = load_keys(boto3.client("ssm"))
    store = AwsStore(
        boto3.client("s3"), boto3.client("dynamodb"), os.environ["BUCKET"], os.environ["TABLE"]
    )
    summary = run_once(
        load_config(DEFAULT_CONFIG),
        http,
        store,
        account.jira(http),
        account.confluence(http),
        account.links(),
        clock=lambda: datetime.now(UTC),
        sleep=sleep,
        github_token=github_token,
    )
    for result in summary.results:
        if result["status"] != "ok":
            print(f"{result['status']} {result['check_id']} {result['kind']} {result['detail']}")
        elif result["first_problem"]:
            print(f"ok {result['check_id']} after {result['first_problem']}")
    for problem in summary.problems:
        print(f"PROBLEM {problem}")
    if summary.started:
        # Only a run that got this far counts. Silence is what sets off the alarm.
        print(metrics_line(len(summary.problems)))
    return {
        "started": summary.started,
        "checks": len(summary.results),
        "not_ok": sum(r["status"] != "ok" for r in summary.results),
        "problems": len(summary.problems),
    }
