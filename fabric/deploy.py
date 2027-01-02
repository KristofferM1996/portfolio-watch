"""Builds everything in Fabric from the files in this folder. Safe to run again.

    python fabric/deploy.py
    python fabric/deploy.py --demo      # a separate report with made-up data, clearly marked

Needs a Fabric capacity, `az login`, `aws login`, and the connection from connect.py.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # also when it is started with python -m

from api import CONNECTION, WORKSPACE, Fabric
from demo_history import demo_runs
from report import model_parts, report_parts

from portfolio_watch import aws

HERE = Path(__file__).parent


def lakehouse(fabric: Fabric, workspace: str, name: str) -> dict:
    base = f"/workspaces/{workspace}/lakehouses"
    if not fabric.find(base, name):
        fabric.call("POST", base, {"displayName": name})
    for _ in range(30):  # the SQL endpoint that the report reads from is ready a bit later
        found = fabric.find(base, name)
        if found:
            found = fabric.call("GET", f"{base}/{found['id']}")
            endpoint = found["properties"].get("sqlEndpointProperties") or {}
            if endpoint.get("provisioningStatus") == "Success":
                return found
        time.sleep(5)
    raise SystemExit("The lakehouse did not become ready")


def shortcut(fabric: Fabric, workspace: str, lake: str, region: str, stack_name: str) -> None:
    connection = fabric.find("/connections", CONNECTION)
    if connection is None:
        raise SystemExit("Run connect.py first")
    bucket = aws.deployed_outputs(aws.session(region), stack_name)["Bucket"]
    target = {
        "location": f"https://{bucket}.s3.{region}.amazonaws.com",
        "subpath": "/runs",
        "connectionId": connection["id"],
    }
    fabric.call(
        "POST",
        f"/workspaces/{workspace}/items/{lake}/shortcuts?shortcutConflictPolicy=CreateOrOverwrite",
        {"path": "Files", "name": "runs", "target": {"amazonS3": target}},
    )


def notebook_parts(workspace: str, lake: dict, demo: bool) -> dict:
    code = (HERE / "load_history.py").read_text(encoding="utf-8")
    if demo:
        code = f"DEMO_RUNS = {demo_runs()!r}\n\n{code}"
    content = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "cells": [
            {
                "cell_type": "code",
                "source": code.splitlines(keepends=True),
                "execution_count": None,
                "outputs": [],
                "metadata": {},
            }
        ],
        "metadata": {
            "language_info": {"name": "python"},
            "dependencies": {
                "lakehouse": {
                    "default_lakehouse": lake["id"],
                    "default_lakehouse_name": lake["displayName"],
                    "default_lakehouse_workspace_id": workspace,
                }
            },
        },
    }
    return {"notebook-content.ipynb": json.dumps(content)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="a separate report, made-up data")
    parser.add_argument("--region", default=aws.REGION)
    parser.add_argument("--stack-name", default=aws.STACK)
    args = parser.parse_args()
    demo = args.demo
    suffix = " DEMO" if demo else ""
    fabric = Fabric()
    workspace = fabric.workspace()
    lake = lakehouse(fabric, workspace, "portfolio_watch_demo" if demo else "portfolio_watch")
    if not demo:
        shortcut(fabric, workspace, lake["id"], args.region, args.stack_name)
        print("The history in S3 is visible in the lakehouse")

    notebook = fabric.item(
        workspace,
        "notebooks",
        f"Load history{suffix}",
        notebook_parts(workspace, lake, demo),
        format="ipynb",
    )
    started = time.monotonic()
    fabric.call(
        "POST", f"/workspaces/{workspace}/items/{notebook}/jobs/instances?jobType=RunNotebook"
    )
    print(f"The notebook built the tables in {time.monotonic() - started:.0f} seconds")

    endpoint = lake["properties"]["sqlEndpointProperties"]
    fabric.call(
        "POST", f"/workspaces/{workspace}/sqlEndpoints/{endpoint['id']}/refreshMetadata", {}
    )
    model = fabric.item(
        workspace,
        "semanticModels",
        WORKSPACE + suffix,
        model_parts(endpoint["connectionString"], endpoint["id"]),
    )
    fabric.item(workspace, "reports", WORKSPACE + suffix, report_parts(model, demo))
    print("The data model and the report are ready")


if __name__ == "__main__":
    main()
