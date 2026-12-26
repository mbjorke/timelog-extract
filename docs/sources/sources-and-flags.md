# Sources and flags — how collection works

This document explains how **data sources**, **CLI flags**, and `--exclude` interact. It exists so expectations match the implementation (see `core/pipeline.py`, `core/collector_registry.py`, `core/analytics.py`).

## There is no shared “base timeline”

Each **collector** either **runs** for the requested date range and **returns a list of events**, or is **skipped** (disabled / missing prerequisites / error). Events are **concatenated** into one list (`collect_all_events` in `core/pipeline.py`).

- **Turning off a source** means that collector **does not read** its backing store and contributes **zero** events. Nothing is “still there but hidden.”
- **Turning on a source** means that collector **may** produce events, subject to what exists on disk and the date range.

So: sources are **not** filters on a single precomputed dataset; they are **independent producers** merged at report time.

## Source toggles (consent / availability)

Examples include `--chrome-source`, `--safari-source`, `--mail-source`, `--github-source` (see CLI help for exact names and defaults). Safari history is macOS-only (`~/Library/Safari/History.db`) and needs Full Disk Access, same as other Library databases.

`core/collector_registry.build_collector_specs` marks collectors as enabled or disabled with an optional **reason** (e.g. consent off, database not found, no GitHub username). Disabled collectors are not invoked; enabled ones run and append events.

Toggl follows the same pattern with **auto-detection**: when `TOGGL_API_TOKEN` exists, the Toggl source is enabled; otherwise it is disabled with a clear reason in `collector_status`.

Figma is **auto** by default (`--figma-source auto`). It enables when Figma Desktop `settings.json` is readable or `FIGMA_TOKEN` is set. Local collection reads file titles and timestamps only; the optional API reads version history. Setup: [`../runbooks/figma-source.md`](../runbooks/figma-source.md).

Slack follows the same external-API pattern with **auto-detection**: when `SLACK_USER_TOKEN` or `SLACK_API_TOKEN` exists (or a token is saved in hive), the Slack source is enabled. `--slack-source off` skips it. The collector reads messages **you sent** via read-only `search.messages` and keeps timestamps plus workspace/channel labels only — never message text. Canonical Hive key: `slack`. Setup: [`../runbooks/slack-source.md`](../runbooks/slack-source.md).

Jira worklog posting is available via `gittan jira-sync` (separate from source collection). It uses `JIRA_BASE_URL`, `JIRA_EMAIL`, and `JIRA_API_TOKEN`, and supports dry-run plus per-worklog confirmation before posting.

Calendar is **opt-in and off by default** (`--calendar-source on`). It reads the local macOS Calendar database read-only (subscribed Google/iCloud calendars sync there too, so no per-provider API auth is needed) and requires **Full Disk Access**. You choose which calendars to read and assign an evidence **role per calendar** with `--calendar-names`, e.g. `--calendar-names "TimeReport:primary_claim,Work:scheduled_context"`; bare names default to `scheduled_context`. When `--calendar-source on` but no calendars are selected, the source is disabled with a clear reason. All-day events are excluded and recurring events are not expanded (only stored instances) in this first version. How calendar time is counted is defined by [`../specs/scheduled-reported-time-bridge.md`](../specs/scheduled-reported-time-bridge.md): an event in a `primary_claim` calendar counts its **full duration** as hours (a 09:00–11:00 block is 2.0 h; work evidence inside the block is merged, not added on top), while a `scheduled_context` event stays a point in time and never becomes hours on its own.

Microsoft Teams defaults to **auto** (`--teams-source auto`). It reads local
classic and new-Teams History (visit timestamps and page titles) and, when
`TEAMS_ACCESS_TOKEN` or `MICROSOFT_GRAPH_TOKEN` is set, Graph chat topics and
meeting subjects. Message bodies and `lastMessagePreview` are never requested.
Missing install/token disables the source with a reason in `collector_status`.
See [`../runbooks/teams-source.md`](../runbooks/teams-source.md).

Timely Memory is **opt-in and off by default** (`--timely-memory-source on`). If the Timely Memory desktop tracker is installed, it keeps a local buffer of foreground samples on disk; Gittan can read that buffer **read-only** (WAL-safe copy, the third-party file is never written) as a **presence comparator** (`coverage_comparator` role, same class as Screen Time). Privacy: only sample **timestamps** are read — window titles, app names, and URLs in the buffer are never accessed, and nothing leaves the machine. The result is per-day presence hours in `collector_status` for coverage/gap comparison; it never creates classified project time and never affects billable totals. When the buffer is missing (app not installed or purged), the source reports "not found" and the report completes normally. Spec: [`../task-prompts/timely-memory-collector-spike-task.md`](../task-prompts/timely-memory-collector-spike-task.md).

ActivityWatch is **opt-in and off by default** (`--activitywatch-source on`). It reads the local ActivityWatch database **read-only** and lists time at the computer that no session covers, with app and window title. It is a `coverage_comparator`: it never creates events, hours or project time. `gittan doctor` warns when its newest data is more than three days old. See [`activitywatch-integration.md`](activitywatch-integration.md).

## Per-collector status in JSON output

When you use `--format json`, the truth payload includes `collector_status`: for each named source, whether it was **enabled**, a **reason** string when disabled or failed, and **how many raw events** that collector returned (`core/truth_payload.py`).

Use this to answer “why is Chrome/GitHub/etc. empty?” without guessing.

**Contract: partial failure must be visible, never silent.** A collector that hits
an error mid-run (locked SQLite DB, moved log path, permission change after an OS
update) must record a **degraded** status with the error reason in
`collector_status` — it must not swallow the error and return quietly fewer events.
For a tool people invoice from, the most dangerous number is the one we failed to
collect: a shrunk report caused by a degraded source must never be
indistinguishable from a genuinely light week. Broad `except Exception … pass` in a
collector violates this contract.

The Rich terminal report does **not** print the full `collector_status` table; it shows a **Source Summary** built from **actual events** (counts by `source` field) after inclusion rules.

## `--exclude` is not “exclude this source”

`--exclude` takes **comma-separated keywords**. In `core/analytics.group_by_day`, any event whose `detail` text contains one of those keywords (case-insensitive) is **skipped when grouping by day** for session/hour estimation.

- Collection has **already happened**; `--exclude` only affects **which events participate** in that aggregation step.
- It does **not** match on source name; it matches **substrings in the event detail string**.

If you want to drop an entire source from the report, use **source toggles** (or post-process JSON), not `--exclude`.

## Empty or near-empty reports

If **no** events survive deduplication and inclusion filters, or every collector is off or fails, you get **no activity** for the period (e.g. `gittan status` may print that no activity was tracked).

**Practical checks:**

1. `gittan doctor` — paths and permissions for local files (Chrome, Mail, Cursor, etc.).
2. `--format json` — inspect `collector_status` and `totals.event_count`.
3. Ensure **opt-in sources** are actually enabled (e.g. GitHub username + `--github-source` when you want it on). For **several GitHub logins** or **GitHub Enterprise Server** (`GITHUB_API_BASE_URL`), see [`docs/runbooks/multi-account-git-sources.md`](../runbooks/multi-account-git-sources.md).
4. For **project classification**, remember that **uncategorized** events may be hidden unless `--include-uncategorized` (see `core/events.py`).

## Related docs

- `docs/runbooks/manual-test-matrix-0-2-x.md` — manual scenarios (including “no config file” vs minimal JSON).
- `docs/runbooks/versioning.md` — package version vs JSON payload `version` field.
- `docs/runbooks/jira-worklog-sync.md` — setup and usage for Jira worklog posting.