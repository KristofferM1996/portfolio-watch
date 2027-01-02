# Set it up for real

The parts can be added one at a time. [The README](../README.md) shows how to try it without any account.

## With a real Jira and Confluence

You need a free Atlassian site with a Jira project and a Confluence space, both with the key `PW`,
and two [API tokens with scopes](https://id.atlassian.com/manage-profile/security/api-tokens):

| App | Scopes |
|---|---|
| Jira | `read:jira-work`, `write:jira-work` |
| Confluence | `read:page:confluence`, `write:page:confluence`, `read:space:confluence` |

```
pip install -e ".[local]"
portfolio-watch login           # asks for the keys and stores them encrypted on this computer
portfolio-watch access          # tests the connection without changing anything
portfolio-watch run --real
portfolio-watch logout          # deletes the keys from this computer
```

A new Atlassian site can start on a paid trial. Check the plan under Billing and choose Free.

## On AWS

A Lambda function runs every morning at 06:30 Norwegian time. S3 has one file per run, and DynamoDB
has the current state. Everything is in [template.yaml](../template.yaml). You need an AWS account, the
AWS CLI and the SAM CLI. `aws login` gives keys that expire the same day, so no permanent key is made.

```
pip install -e ".[local,aws]"
aws login --region eu-west-1
portfolio-watch aws-keys        # copies the keys from this computer to AWS, encrypted
sam deploy --stack-name portfolio-watch --region eu-west-1 --resolve-s3 --capabilities CAPABILITY_IAM \
    --parameter-overrides NotificationEmail=YOUR_ADDRESS
```

Confirm the e-mail from AWS, or no alert will reach you.

AWS closes an account on the free plan after six months. Export the history before that:

```
portfolio-watch aws-export FOLDER      # all runs and the current state, as JSON
portfolio-watch aws-import FOLDER      # into a new, empty installation
```

All the `aws-` commands take `--region` and `--stack-name`, if yours are different from the ones above.

To delete everything, export first if you want to keep the history. Then open the bucket in the S3
console and choose Empty. The name is in the output of `sam deploy`. Older versions of the files are
kept for 30 days, and `aws s3 rm` does not remove those. Then:

```
sam delete --stack-name portfolio-watch --region eu-west-1
portfolio-watch aws-delete-keys
```

AWS keeps a free backup of the deleted table for 35 days.

`--resolve-s3` also made a stack called `aws-sam-cli-managed-default` for the uploaded code. Delete it
in the same way if nothing else uses it.

## In Microsoft Fabric

The rest works without this part. Fabric reads the history straight from S3 through a shortcut. A
notebook builds four tables, and a data model and a report show uptime, the most common failures and
the time to fix them. Everything is made from the files in [fabric/](../fabric).

You need a Fabric capacity. My account was refused the free trial, so I used an F2 in Azure for
about an hour. On 1 January 2027 it cost 4.71 NOK per hour in Norway East, plus storage.

```
az login
aws login --region eu-west-1
python fabric/connect.py        # gives Fabric a key that can only read the history, or a new one
python fabric/deploy.py         # builds everything, and can be run again
python fabric/deploy.py --demo  # a separate report with made-up data
```

To delete it, remove the workspace "Portfolio Watch" and the connection "portfolio-watch-history" in
Fabric, and then the capacity in Azure. The AWS key goes away with this command, where `USER` is
`FabricUser` in the output of `sam deploy`. It must be done before `sam delete`:

```
aws iam list-access-keys --user-name USER
aws iam delete-access-key --user-name USER --access-key-id KEY
```
