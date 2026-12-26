# ActivityWatch

[ActivityWatch](https://activitywatch.net/) is a free, open-source time tracker
that runs on your own computer. It records which app and window title is in front,
and when nobody has touched the keyboard or mouse. Gittan can read that to show
time at the computer that no other source explains: writing, spreadsheets, admin
and other work in apps that leave no log.

- **Role:** `coverage_comparator`, the same as Screen Time
  ([evidence policy](../specs/source-evidence-policy.md)).
- **Off** until you ask for it: `gittan report --today --activitywatch-source on`.
- **Never changes hours.** It is not part of observed time, is not attributed to a
  project and is not billable. It gives you a list to look through.

## Setting it up

1. Install ActivityWatch from [activitywatch.net](https://activitywatch.net/).
   Version 0.14.0 (6 October 2026) is the first with a Mac build for Apple Silicon;
   earlier versions need Rosetta there.
2. On a Mac, allow it under System Settings > Privacy & Security > Accessibility.
   Without that there are no window titles.
3. Run `gittan doctor`. The row **ActivityWatch (presence)** says whether it records.

## What you see

After the report, **Outside every session** lists each stretch of at least ten
minutes that no session covers, with the apps that were in front the longest and
the most used window title. Pauses of up to five minutes do not split a stretch, and
pauses are never counted as time. `--format json` has the same list in
`activity_gaps`, with up to three titles for each stretch.

A project or customer filter does not turn your other work into gaps: the
comparison is with everything Gittan collected.

## Where the data is

| App | File, under ActivityWatch's data folder |
| --- | --- |
| Classic app (Python server, the default) | `aw-server/peewee-sqlite.v2.db` |
| Tauri app and `aw-server-rust` | `aw-server-rust/sqlite.db` |

The data folder is `~/Library/Application Support/activitywatch` on macOS and
`~/.local/share/activitywatch` on Linux. ActivityWatch documents these in
[Directories](https://docs.activitywatch.net/en/latest/directories.html), which also
says that the Tauri app follows the `aw-server-rust` path *from the release after
0.14.0*. Gittan therefore looks in every folder directly under the data folder, not
only the two above. If you have used both apps, both databases are read and time
that is in both counts once.

## `gittan doctor`

| Row says | Meaning |
| --- | --- |
| Not found | Not installed, or never started. Not a problem. |
| Recording | Newest data is at most three days old. |
| Stopped recording | Newest data is older. A tracker that died looks like a quiet week, so this is a warning. |
| No app or window names | Idle data arrives but window data does not, often a missing permission. |
| No idle data | Gittan cannot tell when you were there, and counts nothing. |

## Privacy

The database is opened read-only, and nothing is sent anywhere. Reports read app
names, window titles and idle status, only with the source on; `gittan doctor` reads
times only. Titles can be private: they are shown in the terminal and are in the
JSON you export while the source is on. They are not copied to Gittan's evidence log.

## Limits

- Meetings and long reading without touching the keyboard or mouse count as away,
  after ActivityWatch's own limit (three minutes by default).
- Browser addresses (`aw-watcher-web`) are not read; Gittan has Chrome's history.
- Time is not matched to a project. That is for you to do.

## Behavior Contract

```gherkin
Feature: ActivityWatch as an opt-in presence source

  Scenario: Off by default
    Given ActivityWatch has recorded a day
    When a report runs without --activitywatch-source on
    Then its database is not opened

  Scenario: Work without a log becomes visible
    Given two hours in a word processor that no session covers
    When the report runs with the source on
    Then the stretch is listed with its app and window title
    And hours, projects and billable totals are the same as with the source off

  Scenario: Nobody at the computer
    Given a window in front while the idle status is "afk"
    Then that time is not counted

  Scenario: The tracker has stopped
    Given the newest data is more than three days old
    When the user runs gittan doctor
    Then the row warns and says when it last recorded
```

Code: `core/activitywatch.py`, `core/activity_gaps.py`,
`core/doctor_activitywatch_row.py`, `outputs/activity_gaps.py`. Tests:
`tests/test_activitywatch.py`.
