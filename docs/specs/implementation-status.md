# Specs implementation status

Status: active tracker  
Last updated: 2026-06-22

## Purpose

Keep one fast, shared view of which specs are built, partially built, or still planned.

## Status scale

- `not started`: no meaningful implementation landed yet.
- `partial`: some scoped pieces are implemented; exit criteria not fully met.
- `built`: core implementation landed for the stated scope.
- `verified`: built and validated with explicit evidence (tests/runbook/usage checks).

## Current matrix


| Spec                                                   | Current status | Notes / evidence anchor                                                                                                          |
| ------------------------------------------------------ | -------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `docs/specs/report-search-refactor-plan.md`            | `verified`     | Shared helpers are live in `core/cli_report_status.py` and tests pass in full autotest gate.                                     |
| `docs/specs/triage-onboarding-timestamp-spike-spec.md` | `partial`      | S1 (timestamp hints) is built; S2/S3 follow-up still pending per spec text.                                                      |
| `docs/specs/live-terminal-sandbox-demo.md`             | `partial`      | P1 allowlist + deterministic demo server/worker behavior is implemented; later hardening phases remain.                          |
| `docs/specs/ab-rule-suggestions.md`                    | `partial`      | `suggest-rules` / `apply-suggestions` and integrated `review --ab-suggestions` exist; spec remains draft-v2 experiment contract. |
| `docs/specs/classification-integrity-tdd-spec.md`      | `not started`  | Still draft; parts may exist in code, but full TDD scope and exit criteria are not yet closed.                                   |
| `docs/specs/timelog-truth-standard-rfc.md`             | `partial`      | RFC is active; replay tooling baseline exists, but full slice-level DoD remains open (see Timelog Truth DoD Snapshot below).     |
| `docs/specs/behavior-contract-standard.md`             | `built`        | Documentation standard only; defines how specs should express Gherkin behavior contracts.                                       |
| `docs/specs/source-evidence-policy.md`                 | `not started`  | Draft policy for source roles/weights; implementation has not yet emitted a full evidence-role model.                           |
| `docs/specs/source-collector-contract.md`              | `not started`  | Draft contract for future/new collectors; existing collectors are not yet audited against it.                                    |
| `docs/specs/scheduled-reported-time-bridge.md`         | `not started`  | Draft design for a shared `reported_time` record (Calendar/Toggl/Jira map in); root dependency for the Calendar collector. No code yet. |
| `docs/specs/timelog-health-monitor.md`                 | `not started`  | Draft spec for central worklog health and a future macOS menu bar counter.                                                      |
| `docs/specs/local-evidence-shadow-log.md`              | `partial`      | Slice 1 (record contract + volume spike, GH-151/#153), item 3 (durable opt-in `--shadow-log on` capture to a local evidence store directory, append-only JSONL + per-month hash chain), and item 5 (`gittan evidence` health surface), and item 4 (`--shadow-replay` restores stored evidence after source rotation; `auto`, the default, does so when the config keeps the log) are built. Data controls built: `gittan evidence --export / --erase / --prune-older-than`. Remaining: redaction-by-default (own decision slice) and optional auto-compaction. Backlog: `docs/task-prompts/local-evidence-shadow-log-slice1-task.md`. Engine decided JSONL-first from measured volume; pg_duckdb ruled out. |
| `docs/specs/repo-agent-skills.md`                      | `partial`      | First skills materialized in `docs/skills/` (`gittan-product-owner`, `gittan-source-collector`) with thin Cursor + Claude wrappers; remaining candidates (health, shadow-log, calendar, docs-foundation) not started. |
| `docs/specs/intent-capture.md`                         | `not started`  | Draft spec for recording user intention (hashed URL → project) at moment of work; record contract only, capture surfaces downstream. |
| `docs/specs/triage-ux.md`                              | `not started`  | Design-sprint output (five prompts: IA → interaction → AI layer → edge cases → component spec); resumes the paused session in `docs/ideas/triage-design-session-learnings.md` now that both grounding docs exist. Names one decision funnel (signal → session → event scope) across the modal wall, with the already-built anchor/`top_signals`/nudge/plan stack as its backbone. `now` items: unified config-plan executor (folds trim+anchor, op add/remove) and a nudge register. No code yet. |
| `docs/specs/working-directory-anchor-signal.md`        | `built`        | Generalized to a multi-kind **activity anchor** model: events carry an `anchors` map — `dir` (Claude Code/Cursor/Windsurf/Antigravity/Gemini CLI), `branch` (Claude Code `gitBranch`), `label` (Codex `thread_name`). `projects-audit` emits unified **`top_signals`** (schema v2; `rule_type` per row) + `--write-anchor-plan`; `projects-anchor` applies `match_terms` and `tracked_urls`. Nudges: anchor kinds only; hosts stay on `gittan review` (see `docs/ideas/freelance-bridge-planning-arc.md`). Tests: `test_collectors_claude_code_context_dir.py`, `test_projects_audit.py`, `test_report_nudges.py`, `test_anchor_nudge.py`. Next slices: haystack from `anchors+detail` (#4), unified trim/anchor plan executor (#2), nudge registry (#3). |


## Update routine

When a spec changes implementation state:

1. Update the row in this file.
2. Add one concrete evidence anchor (test file, command validation, or PR/commit ref).
3. If status reaches `verified`, ensure the validation evidence is durable and reproducible.

## Timelog Truth DoD Snapshot

Status date: 2026-04-28

| Slice | Current state | Done now | Remaining for DoD |
| --- | --- | --- | --- |
| Slice 1: Reproducibility metadata foundation | `partial` | Truth payload contract and schema plumbing exist; payload versioning and engine API boundaries are in place. | Add explicit run-level reproducibility block keys in standard format and lock tests for required keys. |
| Slice 2: Session evidence + determinism fields | `not started` | No full session-level evidence contract in output yet. | Emit `decision_class`, confidence, matched/negative evidence, fingerprint, and determinism fields for every session. |
| Slice 3: Deterministic replay checker | `partial` | Replay/check tooling and script contract exist (`scripts/timelog_truth_check.sh`, `tests/test_timelog_truth_check_script.py`). | Align output fully to RFC artifact contract and enforce closed-window pass/fail semantics in CI-ready form. |
| Slice 4: Annual + all-project benchmark runner | `not started` | No complete annual/all-project benchmark artifact pipeline yet. | Produce `benchmark_manifest.json` + `benchmark_metrics.json` with active-project coverage accounting and reproducible commands. |
| Slice 5: Gate decision + operator surfacing | `not started` | GO/conditional GO/NO-GO contract documented only. | Surface gate decision and observed/classified/approved split in operator UX (`status`/report surfaces). |

Notes:

- This keeps `docs/specs/timelog-truth-standard-rfc.md` as normative source; this section is execution tracking only.
- Update this table whenever a slice crosses `not started` -> `partial` -> `built` -> `verified`.
