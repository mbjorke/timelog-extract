# Slack source

Status: draft spec  
Last updated: 2026-12-25

## Purpose

Collect Slack activity as **communication context** for project-hour reports.
A Slack message the person sent is a work/time signal. It is not proof of
worked duration by itself, and it is not invoice-approved time.

Canonical source key for Hive / UI matching: `slack`.  
Event and collector display name: `Slack`.  
`core.sources.SOURCE_ALIASES` maps `slack` → `Slack`.

## Source role

Per [`source-evidence-policy.md`](source-evidence-policy.md):

| Field | Value |
| --- | --- |
| Role | `passive_context` |
| Can create sessions? | yes, cautiously |
| Can classify sessions? | yes |
| Can override direct work evidence? | no |
| Attendance | attended (the person posted) |

Slack sits with Apple Mail: communication context, permission-sensitive, useful
for project hints, noisy as duration proof.

## Collection approach

**Read-only Slack Web API** with a user token, matching the existing external
service collectors (GitHub, Toggl):

- Enablement is `auto` / `on` / `off`.
- `auto` runs only when a token is present (`SLACK_USER_TOKEN`,
  `SLACK_API_TOKEN`, or a token saved in `~/.gittan/integrations.json`).
- The collector calls `search.messages` for messages **the authenticated user
  sent** inside the requested date window.
- Local Slack desktop folders (`~/Library/Application Support/Slack` on macOS,
  `~/.config/Slack` on Linux) are detected for `gittan doctor` only. Their
  IndexedDB stores are undocumented, rotate, and contain full message bodies,
  so they are **not** a collection backing store.

Non-goals:

- No write scopes, posting, or reactions.
- No bot-token collection (`search.messages` needs a user token).
- No parsing of Slack desktop caches or logs.

## Privacy

The collector keeps work/time signals only:

- timestamp
- workspace name when the API provides it
- channel name for public/private channels
- a generic label for direct messages and group messages (no counterpart names)
- whether the message is a thread reply

It **discards message text, files, reactions, and permalinks** before an event
is built. Tokens never appear in doctor rows, JSON, logs, or error text.

Classification input is workspace + channel label only.

## Enablement, status, doctor

| Mode | Behavior |
| --- | --- |
| `off` | Read nothing. Disabled: `Slack source disabled via slack_source=off`. |
| `auto` | Enabled only when a token is present; otherwise disabled with a set-token reason. |
| `on` | Same token requirement; missing token is reported clearly. |

`collector_status` distinguishes:

- disabled by `--slack-source off`
- disabled because the token is missing
- enabled with zero events
- enabled with events
- collector error (`failed: true`)

`gittan doctor` shows a **Slack Source** row: mode, token presence (never the
token), optional desktop-app detection, and the next action pointing at
[`../runbooks/slack-source.md`](../runbooks/slack-source.md).

## Date window

The collector requests Slack search pages for the report window, then keeps
only timestamps with `dt_from <= ts <= dt_to`. Slack `ts` values are parsed as
UTC-aware datetimes. Tests pass explicit windows and do not depend on "today".

## Retention

Slack search is a remote API. Events are eligible for the local evidence
shadow log like other collectors: retain timestamp, source, detail, project,
and `source_provenance` ids (`slack_ts`, `slack_channel_id`, `slack_team`),
never message bodies. If Slack reports more search pages than the collector
reads, `collector_status` carries a note that later messages may be missing.

## Behavior Contract

```gherkin
Feature: Slack source collector
  Slack contributes communication context without leaking message content.

  Scenario: Token present collects the person's own messages in the window
    Given a Slack user token is configured
    And search.messages returns a message the user sent in #project-alpha at 13:00
    And the report window is 12:00 to 14:00
    When Gittan collects Slack
    Then one event is returned with source "Slack"
    And the detail names the channel and workspace
    And the detail does not contain the message text
    And the event project is classified from the channel and workspace labels

  Scenario: Messages outside the date window are dropped
    Given Slack returns one message before the window and one inside it
    When Gittan collects Slack for that window
    Then only the in-window message becomes an event

  Scenario: auto without a token reads nothing
    Given no Slack token is configured
    And --slack-source is auto
    When a report runs
    Then the Slack collector is disabled
    And collector_status explains that a token is missing
    And no Slack API request is made

  Scenario: off does not read Slack
    Given a Slack token is configured
    And --slack-source is off
    When a report runs
    Then Slack is disabled by the source setting
    And no Slack API request is made

  Scenario: API failure is visible
    Given Slack is enabled
    And the Slack API returns an error
    When Gittan collects Slack
    Then collector_status is failed with the error reason
    And the report still completes for other sources

  Scenario: Doctor reports configuration without secrets
    Given gittan doctor runs
    Then a Slack Source row is shown
    And the row never prints the token
    And a missing token names the runbook next action
```

## Traceability

- story_id: GH-685
- spec_status: draft
- implementation_status: built
- created_at: 2026-12-25
- last_updated_at: 2026-12-26
- implementation.pr: https://github.com/mbjorke/timelog-extract/pull/668
- implementation.branch: cursor/slack-source-collector-2198
- implementation.commits: ["b1bbf4f"]
- validation.evidence: tests/test_slack.py, bash scripts/run_autotests.sh
- validation.decision: GO
- covers: Slack
- changelog:
  - 2026-12-25: Initial Slack source contract (passive_context, API token, privacy).
  - 2026-12-26: Linked the tracking issue GH-685.
