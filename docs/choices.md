# Choices and trials in detail

The short version is in [the README](../README.md).

## Choices

**AWS SAM.** It is made for small Lambda systems, has no state file to look after, and one command
deletes almost everything.

**Silence is the alarm.** The function reports each completed run. If 26 hours pass without one, AWS
sends an e-mail. AWS looks at such a long period only once an hour, so it can take two hours more.
It does not matter why: a crash, a broken schedule and a lost key look the same.
Another alarm says that Jira or Confluence did not accept everything, for example because a key
has expired.

**Small permissions.** The function can only use its own bucket, table, log and keys. A test records
the calls the code makes and fails if the role allows more or less than that.

**No duplicate issues.** Jira can create an issue even though the answer gets lost, and its search
can be minutes behind. Every incident therefore has its own label, and the program writes down that
it is about to create the issue before it does. After a lost answer it searches for the label. It
only tries again if the issue is still missing more than an hour later.

**"The project is down" is not "the check failed".** A 404 is a clear answer. A rate limit at
GitHub, or no connection at our end, says nothing about the project. Such a result never opens or
closes an issue about a project. If a check fails like this two runs in a row, there is one issue
about the monitoring itself. If a page does not answer, two unrelated sites decide which it is.

**Short outages.** Whatever is not OK is checked again after 30 and 90 seconds. Red tests are not,
because they do not fix themselves. Jira and Confluence get a second attempt after 30 seconds. An
issue is never created twice because of that: the program searches first, and waits if it is unsure.

**Old tests.** Green tests can be old because nothing has changed, and that is fine. The status page
shows the date of the newest run. For a project with tests on a schedule, `max_test_age_days` turns
a run that is too old into a failure.

**Results first.** The result is saved before Jira and Confluence are contacted. What they did not
receive is kept in order and sent in the next run. The state remembers the last run it has handled,
so a result that was saved right before a crash is handled first in the next run.

**My own text is safe.** The program only replaces what is between two markers on the status page.
If I write, or change a link or a picture, between them, my version is moved below. If a marker is damaged, the page is left alone.
Runbooks are created once and never changed.

**An issue I close stays closed.** If I close an issue while the failure is still there, I have
decided something, so the program does not open it again. It goes on with one comment a day, and the
status page still shows the failure.

**A 404 is not always a deleted issue.** If I delete an issue, the program respects that and makes no
new one. But Jira also answers 404 when the whole site is closed, so the program asks for the project
before it believes that the issue is gone.

**Honest uptime.** Uptime is always shown with the number of days measured. The status page uses the
last 90 runs, and Fabric uses the whole history. Days when the check
itself failed are not counted. Demo data is labelled as demo data.

## Tried against the real services

One deliberate failure went from start to closed issue in a real Jira: a page address that does not
exist. The answer from Jira was thrown away on purpose after the issue had been created, and there
was still only one issue. Text written in the real Confluence editor, both below and between the
markers, was kept.

The trial also found a bug that the fakes could not: the Confluence editor swaps the parameters of a
status badge when a page is saved, so the program believed that a person had changed the text. It is
fixed, and the test now does what the real editor does.

On AWS, a run took five seconds and all 15 checks at the time were OK. The scheduler then started three runs in a
row by itself, five minutes apart on the same night, and all were OK. The alarm rule was tested with minutes
instead of hours: five minutes after the last run, AWS sent the e-mail.

In Fabric, the notebook read the real history from S3, and the data model gave the same numbers as
the status page: 100 % uptime, one day measured, no failures.
