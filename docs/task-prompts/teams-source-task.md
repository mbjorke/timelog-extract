# Task Story: Add Microsoft Teams As A Source

Use this task story to implement first-class source support for Microsoft Teams
activity in Gittan with safe defaults, strict privacy, and clear diagnostics.

## Traceability

- story_id: GH-673
- spec_status: approved
- implementation_status: built
- created_at: 2026-12-25
- last_updated_at: 2026-12-30
- implementation.pr: #669
- implementation.branch: cursor/teams-source-collector-d710
- implementation.commits: []
- validation.evidence: tests/test_collectors_teams.py, tests/test_doctor_source_rows.py, tests/test_doctor_collector_rows.py; fixture report collector_status Microsoft Teams enabled with 1 event
- validation.decision: conditional GO
- covers: Microsoft Teams
- changelog:
  - 2026-12-25: Initial task story and Behavior Contract for the Teams collector.
  - 2026-12-25: Collector, doctor rows, and fixture tests built.
  - 2026-12-25: Meetings never start, extend, bridge, or take hours, also when replayed from the evidence log; failed Graph pages keep earlier pages.
  - 2026-12-26: Only Teams meetings are read from the calendar, private subjects stay out, and `gittan map` and commit-first no longer read Teams.
  - 2026-12-30: `auto` leaves the macOS app containers alone; a report stood still there while macOS asked for access.

## Why this matters

Teams chats, channels, and meetings are daily work context for many people.
Without a dedicated source, that activity is invisible unless it also appears
in Calendar or Chrome. Gittan needs timestamps and project-matching hints from
Teams without reading message bodies.

## Goal

Add a Microsoft Teams collector (`teams` key, display name **Microsoft Teams**)
that contributes passive/scheduled context, reports diagnosable
`collector_status`, and shows up in `gittan doctor`.

## Source role

Per `docs/specs/source-evidence-policy.md`:

- Chat and channel activity: `passive_context` (same class as Apple Mail).
- Meeting records: `scheduled_context` (same class as Calendar). They may
  classify a session and appear as supporting evidence. They do not create
  worked hours by themselves (`span_end` is not set).

The source as a whole is registered as `passive_context`. Meeting events carry
private metadata `teams_kind=meeting` so later weighting can treat them as
scheduled context.

## Collection paths (v1)

Local-first, read-only:

1. Classic Teams desktop data (macOS Application Support, Linux `~/.config`).
2. New Teams v2 containers (macOS `com.microsoft.teams2` / group container;
   Linux MSTeams / teams-for-linux profiles).
3. Chromium/WebView **History** inside those roots: visit timestamps plus page
   titles (team/channel/meeting hints). Message stores (IndexedDB reply chains,
   chat caches) are never opened.

Optional remote path, consistent with GitHub/Toggl:

- Read-only Microsoft Graph when `TEAMS_ACCESS_TOKEN` or
  `MICROSOFT_GRAPH_TOKEN` is set.
- Endpoints: `/me/chats` (topic, type, lastUpdated — no messages, no
  `lastMessagePreview`), `/me/calendar/calendarView` (subject and times).
- HTTPS only; token never printed.

## Privacy

- Extract timestamps and titles/topics used as project-matching hints.
- Never read, persist, or surface chat/channel message bodies, previews,
  attachments, or participant lists.
- Doctor and errors never print the Graph token.

## Retention

Local Teams caches rotate. Events carry stable private ids (`_teams_event_id`)
so the shadow log can retain the title/timestamp record without copying the
raw History DB or Graph payloads.

## Enablement

`--teams-source auto|on|off` (default `auto`):

- `off`: read nothing.
- `auto`: run when local Teams History exists or a Graph token is present;
  otherwise disable with a clear reason. Never touches the macOS app containers
  of new Teams, since macOS stops the reader until someone answers its question.
- `on`: try to run; missing prerequisites stay visible in status/doctor.

## Non-goals (v1)

- No IndexedDB/LevelDB message parsing.
- No posting, presence writes, or Graph send APIs.
- No hive settings UI for the token (env/CLI is enough for this slice).
- Meeting duration does not become billable hours.

## Behavior Contract

```gherkin
Feature: Microsoft Teams source collector
  Teams contributes timestamps and titles as context, never message content.

  Scenario: Local History yields in-window title events
    Given a fixture Teams History database with a visit titled "Project Alpha standup"
    And the visit timestamp is inside the report window
    When Gittan collects Microsoft Teams
    Then one event is returned with source "Microsoft Teams"
    And the detail contains the visit title
    And the event does not contain message body text

  Scenario: Date window excludes visits outside the range
    Given Teams History visits on 2026-04-01 and 2026-04-03
    When the report window is 2026-04-01 only
    Then only the 2026-04-01 visit is returned

  Scenario: Missing install and token disables auto mode
    Given --teams-source auto
    And no Teams History is present
    And no Graph token is configured
    When collector specs are built
    Then Microsoft Teams is disabled with a missing-prerequisite reason

  Scenario: Auto leaves new Teams on macOS alone
    Given --teams-source auto
    And new Teams is installed on macOS
    When collector specs are built
    Then no path under Library/Containers or Library/Group Containers is touched
    And the reason says to use --teams-source on

  Scenario: Explicit off reads nothing
    Given --teams-source off
    And Teams History exists
    When collector specs are built
    Then Microsoft Teams is disabled via the source setting

  Scenario: Graph token collects chat and meeting metadata
    Given a Graph fixture with a chat topic and a calendar meeting
    When Teams collection runs with a token
    Then events use chat topics and meeting subjects
    And lastMessagePreview and message bodies are absent from events

  Scenario: Graph HTTP failure is a collector error
    Given a Graph token
    And the Graph fixture returns HTTP 401
    When Teams collection runs
    Then collection raises
    And collector_status can record a collector error

  Scenario: Doctor reports local install and token state
    Given gittan doctor
    Then a Microsoft Teams row reports not installed, readable, or no read access
    And a Teams Source row reports mode, token presence, and next action
    And the token value is never printed
```

## Tests required

- Fixture History extraction and date-window filtering
- Missing / unconfigured / off / error `collector_status` paths
- Graph metadata without message content
- Doctor rows and source labels
- No live user data

## Acceptance criteria

- Source key `teams`, display name `Microsoft Teams`
- Role, privacy, enablement, doctor, and fixture tests as above
- `bash scripts/run_autotests.sh` passes
