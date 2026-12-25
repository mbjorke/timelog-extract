# Task Prompt: Safari history collector

## Traceability

- story_id: pending
- spec_status: approved
- implementation_status: built
- created_at: 2026-12-25
- last_updated_at: 2026-12-25
- implementation.pr: pending
- implementation.branch: cursor/safari-history-collector-6a11
- implementation.commits: []
- validation.evidence: tests/test_safari_collect.py + tests/test_safari_status_doctor.py; bash scripts/run_autotests.sh
- validation.decision: GO
- covers: Safari
- changelog:
  - 2026-12-25: Initial spec and Behavior Contract for the Safari history source.
  - 2026-12-25: Collector, doctor row, fixture tests, and CLI flags landed.

## Problem

Gittan already reads Chrome history as passive browser context. People who work
in Safari leave the same kind of visit evidence in
`~/Library/Safari/History.db`, which Gittan does not read. Hive and the CLI
need a canonical source key `safari` so that history can show up next to Chrome.

## Source role and retention

- **Role:** `passive_context` (same class as Chrome). Safari visits can classify
  a session and support project hints. They do not override direct work
  evidence and they are noisy as duration proof.
- **Retention:** Safari rotates and the person can clear history. The source is
  eligible for the local evidence shadow log as normalized visit records, not a
  raw copy of `History.db`.
- **Privacy:** read-only. Event `detail` follows Chrome (title / URL handling).
  Mail and calendar page titles are marked `private_title`. Nothing leaves the
  machine.

## Behavior Contract

```gherkin
Feature: Safari history as a Gittan source
  Safari visits are supporting browser evidence, keyed as safari / Safari.

  Scenario: Cocoa timestamps become UTC events
    Given a Safari History.db fixture with a visit at a known Cocoa timestamp
    When the Safari collector reads the requested date window
    Then it returns an event whose source is "Safari"
    And the timestamp is timezone-aware UTC converted from seconds since 2001-01-01

  Scenario: Date window is respected
    Given Safari visits both inside and outside the report window
    When the collector runs
    Then only visits inside the window are returned

  Scenario: Off reads nothing
    Given --safari-source off
    When a report runs
    Then History.db is not read
    And collector_status marks Safari disabled by the source setting

  Scenario: Missing database fails closed
    Given Safari history is enabled
    And History.db is missing
    When a report runs
    Then collector_status explains that the Safari history database was not found
    And the report still completes

  Scenario: Non-macOS is diagnosable
    Given the host is not macOS
    And no override history path is configured
    When a report runs
    Then Safari is disabled with a reason that it is only available on macOS

  Scenario: Full Disk Access is actionable
    Given History.db exists but the process cannot read it
    When collection or gittan doctor runs
    Then the status is a permission failure
    And doctor tells the person to grant Full Disk Access to the terminal or runner

  Scenario: Locked database is read from a copy
    Given Safari holds History.db open
    When the collector runs
    Then it reads a temporary copy, matching the Chrome SQLite lock handling
```

## Non-goals

- Firefox, Slack, Teams, Figma, or Notion collectors.
- Writing to Safari's database.
- Treating Safari visits as invoice truth.
