"""The AWS side: storage in S3 and DynamoDB, and keys in Parameter Store.

boto3 clients are passed in. Lambda already has boto3, so nothing is bundled with the code.
"""

import contextlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields
from datetime import datetime

from .account import Account
from .incidents import empty_state
from .store import LOCK_LEASE, RECENT_RUNS, Store

STACK = "portfolio-watch"
REGION = "eu-west-1"  # Stockholm does not have the budget warning
KEYS = "/portfolio-watch"  # where the keys are in Parameter Store
ALL_RUNS = 1_000_000


class AwsStore:
    """S3 has one file per run and is the history. DynamoDB has the current state and the lock."""

    def __init__(self, s3, dynamodb, bucket: str, table: str):
        self._s3, self._dynamodb = s3, dynamodb
        self._bucket, self._table = bucket, table
        self._owner = uuid.uuid4().hex

    def acquire_lock(self, now: datetime) -> bool:
        seconds = int(now.timestamp())
        try:
            self._dynamodb.put_item(
                TableName=self._table,
                Item={
                    "pk": {"S": "lock"},
                    "owner": {"S": self._owner},
                    "expires": {"N": str(seconds + int(LOCK_LEASE.total_seconds()))},
                },
                ConditionExpression="attribute_not_exists(pk) OR expires <= :now",
                ExpressionAttributeValues={":now": {"N": str(seconds)}},
            )
        except self._dynamodb.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def release_lock(self) -> None:
        """Only our own lock. If it expired, another run may have taken it."""
        try:
            self._dynamodb.delete_item(
                TableName=self._table,
                Key={"pk": {"S": "lock"}},
                ConditionExpression="#owner = :me",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":me": {"S": self._owner}},
            )
        except self._dynamodb.exceptions.ConditionalCheckFailedException:
            return

    def save_run(self, run: dict) -> None:
        self._s3.put_object(
            Bucket=self._bucket,
            Key=f"runs/{run['run_id']}.json",
            Body=json.dumps(run, ensure_ascii=False).encode(),
            ContentType="application/json",
        )

    def load_runs(self, limit: int = RECENT_RUNS) -> list[dict]:
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix="runs/"
        )
        keys = sorted(item["Key"] for page in pages for item in page.get("Contents", []))

        def read(key: str) -> dict:
            return json.loads(self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read())

        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(read, keys[-limit:] if limit > 0 else []))

    def load_state(self) -> dict:
        answer = self._dynamodb.get_item(
            TableName=self._table, Key={"pk": {"S": "state"}}, ConsistentRead=True
        )
        return json.loads(answer["Item"]["json"]["S"]) if "Item" in answer else empty_state()

    def save_state(self, state: dict) -> None:
        text = json.dumps(state, ensure_ascii=False)
        self._dynamodb.put_item(
            TableName=self._table, Item={"pk": {"S": "state"}, "json": {"S": text}}
        )


def save_keys(ssm, account: Account, github_token: str = "") -> None:
    values = asdict(account) | ({"github_token": github_token} if github_token else {})
    for name, value in values.items():
        ssm.put_parameter(Name=f"{KEYS}/{name}", Value=value, Type="SecureString", Overwrite=True)


def load_keys(ssm) -> tuple[Account, str | None]:
    pages = ssm.get_paginator("get_parameters_by_path").paginate(Path=KEYS, WithDecryption=True)
    values = {p["Name"].rsplit("/", 1)[1]: p["Value"] for page in pages for p in page["Parameters"]}
    missing = [f.name for f in fields(Account) if not values.get(f.name)]
    if missing:
        raise RuntimeError(f"Missing in Parameter Store: {', '.join(missing)}")
    return Account(**{f.name: values[f.name] for f in fields(Account)}), values.get("github_token")


def delete_github_token(ssm) -> None:
    with contextlib.suppress(ssm.exceptions.ParameterNotFound):
        ssm.delete_parameter(Name=f"{KEYS}/github_token")


def delete_keys(ssm) -> int:
    pages = ssm.get_paginator("get_parameters_by_path").paginate(Path=KEYS)
    names = [p["Name"] for page in pages for p in page["Parameters"]]
    for name in names:
        ssm.delete_parameter(Name=name)
    return len(names)


def copy_history(source: Store, target: Store) -> int:
    """Move everything to an empty store. Refuses to mix two histories."""
    if target.load_runs(1) or target.load_state() != empty_state():
        raise SystemExit("The target already has data. Nothing was copied")
    runs = source.load_runs(ALL_RUNS)
    for run in runs:
        target.save_run(run)
    target.save_state(source.load_state())
    return len(runs)


def session(region: str = REGION):
    try:
        import boto3
    except ImportError:
        raise SystemExit('Install the AWS library first: pip install -e ".[aws]"') from None
    return boto3.Session(region_name=region)


def deployed_outputs(aws, stack_name: str = STACK) -> dict[str, str]:
    stack = aws.client("cloudformation").describe_stacks(StackName=stack_name)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack["Outputs"]}


def deployed_store(aws, stack_name: str = STACK) -> AwsStore:
    outputs = deployed_outputs(aws, stack_name)
    return AwsStore(aws.client("s3"), aws.client("dynamodb"), outputs["Bucket"], outputs["Table"])
