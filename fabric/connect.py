"""Gives Fabric read access to the history in S3.

Makes a key for the AWS user that can only read the history, and hands it straight to Fabric, which
stores it encrypted. The key is never shown or saved on this computer. Run it again to replace it.
"""

import time

from api import CONNECTION, Fabric, FabricError

from portfolio_watch import aws


def main() -> None:
    fabric, session = Fabric(), aws.session()
    outputs = aws.deployed_outputs(session)
    user, iam = outputs["FabricUser"], session.client("iam")
    old = iam.list_access_keys(UserName=user)["AccessKeyMetadata"]

    print("This makes a key that can only read the history of Portfolio Watch,")
    print("and stores it encrypted in Fabric. It is not shown.")
    input("Press Enter to go on, or Ctrl+C to stop: ")
    if existing := fabric.find("/connections", CONNECTION):
        fabric.call("DELETE", f"/connections/{existing['id']}")
    for key in old:
        iam.delete_access_key(UserName=user, AccessKeyId=key["AccessKeyId"])

    key = iam.create_access_key(UserName=user)["AccessKey"]
    iam.get_waiter("user_exists").wait(UserName=user)
    url = f"https://{outputs['Bucket']}.s3.{aws.REGION}.amazonaws.com"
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
        _create(fabric, body)
    except BaseException:
        iam.delete_access_key(UserName=user, AccessKeyId=key["AccessKeyId"])
        print("It did not work, and the key is deleted again.")
        raise
    print("Done. Fabric can read the history.")


def _create(fabric: Fabric, body: dict) -> None:
    for attempt in range(5):  # a new key can need some seconds before AWS accepts it
        time.sleep(10)
        try:
            fabric.call("POST", "/connections", body)
            return
        except FabricError as error:
            if attempt == 4:
                raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
