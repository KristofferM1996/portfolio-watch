# Portfolio Watch

[![Tests](https://github.com/KristofferM1996/portfolio-watch/actions/workflows/tests.yml/badge.svg)](https://github.com/KristofferM1996/portfolio-watch/actions/workflows/tests.yml)

**Checks my eleven other projects every morning, and opens a Jira issue when one of them stops working.**

My projects can stop working without me noticing. Portfolio Watch closes the issue when the problem is
fixed, and keeps a status page up to date. If the monitoring itself stops, I get an e-mail.

## [Break one of my projects in your browser](https://kristofferm1996.github.io/portfolio-watch/)

Choose what fails, run the next morning and see what lands in Jira. It is the real Python program,
running in the browser with a stand-in for Jira and Confluence.

![Portfolio Watch. Eleven projects, checked every morning. 24 of 24 checks OK on 1 January 2027.](docs/banner.svg)

`Python` · `AWS Lambda` · `S3` · `DynamoDB` · `Jira` · `Confluence` · `Microsoft Fabric` · `GitHub Actions`

- **It runs for real.** Every morning on AWS, against real websites, Jira and Confluence.
- **It is safe to leave alone.** No duplicate issues, no lost results and no overwritten notes, also
  when Jira or Confluence is down.
- **Anyone can try it.** The demo and all 212 tests run without accounts or keys.

## What it looks like

**Microsoft Fabric** shows the history. This picture has 30 made-up days, because
[the real report](docs/fabric-report.png) has only one day of data, and the 15 checks I had then.

![Fabric report with demo data](docs/fabric-report-demo.png)

<table>
<tr><th width="50%">Confluence, updated after every run</th><th width="50%">Jira, one issue per failure</th></tr>
<tr>
<td valign="top"><img src="docs/confluence-status.png" alt="Status page in Confluence with 15 of 15 checks OK"><br><br>Taken before the newest web pages were added. There are 24 checks now.</td>
<td valign="top"><img src="docs/jira-issue.png" alt="An issue in Jira with the error, the address and a link to a runbook"><br><br>From a trial with a page that does not exist. The program opened the issue, and closed it when the page was back.</td>
</tr>
</table>

## How it works

![The parts of the system and how they talk to each other](docs/architecture.svg)

| Part | What it does | Look at |
|---|---|---|
| **AWS** | Runs every morning, keeps the history and sends the alarm. All of it is code. | [template.yaml](template.yaml) |
| **Jira** | One issue per failure, also when an answer is lost. | [jira.py](src/portfolio_watch/jira.py) |
| **Confluence** | One status page, and a runbook for each kind of failure. | [confluence.py](src/portfolio_watch/confluence.py) |
| **Microsoft Fabric** | Reads the history from S3 into a data model and a report. | [fabric/](fabric) |
| **Tests** | The failures that are hard to get right. | [test_jira.py](tests/test_jira.py) |

## The hard part

Jira can create an issue even though the answer never arrives. A simple program would try again and
make two. I did this to the real Jira by throwing its answer away: still one issue.

![Five days of one failure, and only one issue](docs/one-issue.svg)

## Try it

Needs Python 3.13 or newer. No accounts and no keys.

```
python -m venv .venv
.venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
pip install -e ".[dev]"

portfolio-watch demo            # one failure from start to closed issue, with made-up data
portfolio-watch check           # check the real sites, save nothing. Exit code 1 if one is down
portfolio-watch run             # real checks, fake Jira and Confluence, saved in data/
portfolio-watch heartbeat       # exit code 1 if no run has completed for 26 hours
python scripts/build_demo.py --serve   # the web page, on your own PC
pytest
```

![What the demo prints: one failure and one issue, closed when the page works again](docs/demo.svg)

The projects are listed in [projects.toml](src/portfolio_watch/projects.toml).

[Set it up for real](docs/setup.md): connect Jira and Confluence, deploy to AWS, build the Fabric
report, move the history to a new account, and delete everything again.

## Choices worth explaining

| Choice | Why |
|---|---|
| **Save first, then tell others** | If Jira or Confluence is down, the result is kept and sent in the next run. A result saved right before a crash is found again too. |
| **"Down" is not "could not check"** | A 404 is an answer. A rate limit or a dead connection says nothing about the project, and never opens an issue about it. |
| **Try again before complaining** | A short outage is checked again after 30 and 90 seconds. |
| **Silence sets off the alarm** | It does not matter why the monitoring stopped. No completed run for 26 hours gives an e-mail. |
| **What I write is never overwritten** | The program owns only the part of the page between two markers. Text, links or pictures I put there are moved below. |
| **Smallest possible access** | A test fails if the AWS role allows more, or less, than the code uses. |
| **AWS SAM** | Made for small Lambda systems, and one command deletes almost everything. |

[More about the choices, and what the trials found](docs/choices.md)

## Tests

The tests run without network, accounts or keys, and any attempt to use the network fails the test.
Fake versions of Jira and Confluence can lose an answer, lag behind and go down.

The trial against the real services found a bug that the fakes could not: the Confluence editor
changes the markup when a page is saved, and the program took that for text written by a person. It
is fixed and tested.

## Limits

- The fakes follow Atlassian's documentation and what I saw in the trial above. They are not proof
  that the real services always agree.
- The 26-hour alarm has gone off once, right after the deployment, when there were no earlier runs.
  It has not been tested by stopping a system that had been running for days.
- The alarm lives in the same AWS account as the function. When AWS closes the account, both stop.
  The status page shows the time of the last check, and the closing date belongs in a calendar.
- Three automatic runs in one night show that the schedule works, not that it is stable over months.
- The history is one day old. The report with failures in it uses made-up data.
- The notebook in Fabric has to be started by hand. Nothing runs there now.
- React pages are checked for their HTML, scripts and stylesheets, and that those files are not empty
  or a web page. Nothing opens them in a browser, so an error inside the JavaScript is not found.
- Only the first megabyte of a page is read. If the text is missing from that part, the page counts as
  not checked.

The code was written with AI coding agents. I decide what to build, review it and test it. [MIT licence](LICENSE).
