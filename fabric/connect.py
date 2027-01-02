"""Gives Fabric read access to the history in S3.

Makes a key for the AWS user that can only read the history, and hands it straight to Fabric, which
stores it encrypted. The key is never shown or saved on this computer. Run it again to replace it.
The old key works until Fabric has accepted the new one.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # also when it is started with python -m

from api import CONNECTION, Fabric, FabricError

from portfolio_watch import aws


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", default=aws.REGION)
    parser.add_argument("--stack-name", default=aws.STACK)
    args = parser.parse_args()
    fabric, session = Fabric(), aws.session(args.region)
    outputs = aws.deployed_outputs(session, args.stack_name)
    user, iam = outputs["FabricUser"], session.client("iam")
    old = iam.list_access_keys(UserName=user)["AccessKeyMetadata"]
    if len(old) > 1:
        raise SystemExit(f"AWS allows two keys, and {user} has both. Delete the unused one first")

    print("This makes a key that can only read the history of Portfolio Watch,")
    print("and stores it encrypted in Fabric. It is not shown.")
    input("Press Enter to go on, or Ctrl+C to stop: ")
    url = f"https://{outputs['Bucket']}.s3.{args.region}.amazonaws.com"
    existing = fabric.find("/connections", CONNECTION)
    if existing and existing["connectionDetails"]["path"].rstrip("/") != url:
        raise SystemExit(
            f"Delete the connection {CONNECTION} in Fabric first. It has another bucket"
        )

    key = iam.create_access_key(UserName=user)["AccessKey"]
    body = {
        "connectivityType": "ShareableCloud",
        "displayName": CONNECTION,
        "connectionDetails": {
            "type": "AmazonS3",
            "creationMethod": "AmazonS3.Storage",
            "parameters": [{"dataType": "Text", "name": "url", "value": url}],
        },
        "privacyLevel": "Private",
        "credentialDetails": {
            "singleSignOnType": "None",
            "connectionEncryption": "NotEncrypted",
            "skipTestConnection": False,
            "credentials": {
                "credentialType": "Basic",
                "username": key["AccessKeyId"],
                "password": key["SecretAccessKey"],
            },
        },
    }
    try:
        _save(fabric, existing, body)
    except BaseException:
        iam.delete_access_key(UserName=user, AccessKeyId=key["AccessKeyId"])
        print("It did not work. The new key is deleted again, and the old one is not changed.")
        raise
    for last in old:
        iam.delete_access_key(UserName=user, AccessKeyId=last["AccessKeyId"])
    print("Done. Fabric can read the history.")


def _save(fabric: Fabric, existing: dict | None, body: dict) -> None:
    """A connection that is there keeps its id, so the shortcut to the history still works."""
    method, path = "POST", "/connections"
    if existing:
        method, path = "PATCH", f"/connections/{existing['id']}"
        body = {k: v for k, v in body.items() if k != "connectionDetails"}  # cannot be changed
    for attempt in range(5):  # a new key can need some seconds before AWS accepts it
        time.sleep(10)
        try:
            fabric.call(method, path, body)
            return
        except FabricError as error:
            if attempt == 4:
                raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
