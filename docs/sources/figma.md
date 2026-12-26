# Figma source

Status: active  
Last updated: 2026-12-25

Gittan reads Figma as a design-tool work source. Display name: **Figma**.
Hive / UI key: `figma`.

Evidence role: `direct_work_evidence` (see
[`../specs/source-evidence-policy.md`](../specs/source-evidence-policy.md)).
Design work in Figma is attended authorship, like Cursor or VS Code. Chrome
visits to `figma.com` stay `passive_context` through the Chrome collector.

Collector contract:
[`../specs/source-collector-contract.md`](../specs/source-collector-contract.md).

## What is read

Local-first, read-only:

| Platform | Settings file |
| --- | --- |
| macOS | `~/Library/Application Support/Figma/settings.json` |
| Linux (official / generic) | `~/.config/Figma/settings.json` |
| Linux (`figma-linux`) | `~/.config/figma-linux/settings.json` |
| Windows | `%APPDATA%\Figma\settings.json` |

From that file Gittan keeps file titles, file keys, and timestamps
(`lastModified`, `last_modified`, `timestamp`, `closedAt`, `updatedAt`,
`lastOpened`). Open tabs without a timestamp contribute file keys for the
optional API path; they do **not** invent a "now" event.

Optional read-only REST API (`FIGMA_TOKEN`, header `X-Figma-Token`):

- `GET /v1/me` — confirm the token; the user id filters version history.
- `GET /v1/files/:key/versions` — version `created_at` in the report window.
- `GET /v1/teams/:team_id/projects` and `GET /v1/projects/:project_id/files`
  when `FIGMA_TEAM_ID` is set.
- File keys also come from `FIGMA_FILE_KEYS` (comma-separated).

The collector never downloads file document trees, comments, thumbnails, or
plugin source.

## Enablement

`--figma-source auto|on|off` (default `auto`).

| Mode | Behavior |
| --- | --- |
| `off` | Reads nothing. Disabled: `Figma source disabled via --figma-source off`. |
| `auto` | Runs when local `settings.json` is readable **or** `FIGMA_TOKEN` is set. Otherwise disabled with a missing-prereq reason. |
| `on` | Tries to run. If neither local settings nor a token is present, disabled with a clear reason. |

## Privacy

- Read `settings.json` only. Do not read Cookies, Local Storage, IndexedDB, or
  login tokens stored by the desktop app.
- Ignore `clientId`, `userId`, `authedUserIDs`, and any credential-like fields.
- Event `detail` uses the file title (or `Figma file` when unnamed). File keys
  travel in the private `figma_file_key` field, not in terminal titles.
- Doctor and `collector_status` never print `FIGMA_TOKEN`.
- API requests use HTTPS only and stay on `api.figma.com`.

## Retention / shadow log

`settings.json` is rewritten as tabs change, so local titles are volatile.
Version timestamps plus `figma_file_key` are stable enough for the local
evidence shadow log (`docs/specs/local-evidence-shadow-log.md`).

## Doctor

- Local row **Figma**: Not installed / Readable / No read access.
- API row **Figma Source**: mode, whether a token is present, next action
  (`set FIGMA_TOKEN`, `--figma-source on`). Never the token value.
- Setup notes: [`../runbooks/figma-source.md`](../runbooks/figma-source.md).

## Behavior Contract

```gherkin
Feature: Figma source collector
  Figma contributes timestamped design-file evidence without leaking secrets
  or inventing activity outside the report window.

  Scenario: Local recent files in the window become events
    Given Figma Desktop settings list a recently closed file "Checkout flow"
    And that entry has a lastModified timestamp inside the report window
    When Gittan collects Figma
    Then one event is emitted with source "Figma"
    And the detail includes "Checkout flow"
    And the project is classified from the file title

  Scenario: Date window excludes older local entries
    Given a Figma recent-file timestamp before the report window
    When Gittan collects Figma for that window
    Then that entry is not emitted

  Scenario: Open tabs without timestamps do not invent now
    Given Figma Desktop has an open tab with a title and file key
    And the tab has no timestamp
    When Gittan collects Figma without a token
    Then no event is emitted for that open tab

  Scenario: auto without local install or token is disabled
    Given Figma Desktop is not installed
    And FIGMA_TOKEN is unset
    And --figma-source auto
    When the collector registry builds specs
    Then Figma is disabled
    And the reason mentions Figma Desktop and FIGMA_TOKEN

  Scenario: off reads nothing
    Given --figma-source off
    And a local settings.json exists
    When the collector registry builds specs
    Then Figma is disabled
    And the reason says the source is off

  Scenario: on without prerequisites reports clearly
    Given --figma-source on
    And Figma Desktop is not installed
    And FIGMA_TOKEN is unset
    When the collector registry builds specs
    Then Figma is disabled
    And the reason says Figma is on but prerequisites are missing

  Scenario: API versions in the window become events
    Given FIGMA_TOKEN is set
    And FIGMA_FILE_KEYS names a file
    And the versions API returns a version created inside the window by the current user
    When Gittan collects Figma
    Then one event is emitted for that version
    And the token is not present in the event

  Scenario: API errors surface as collector failure
    Given FIGMA_TOKEN is set
    And the Figma API returns HTTP 403
    When Gittan collects Figma
    Then the collector raises an error
    And collector_status records a failed collector

  Scenario: Doctor reports local install and token presence
    Given gittan doctor runs
    Then a Figma row describes whether Desktop settings are readable
    And a Figma Source row describes mode and token presence
    And neither row prints FIGMA_TOKEN
```
