# Documentation index

This folder is the **single map** for where to put and find docs. Prefer this file when routing new material; keep it updated when you add top-level categories.

**How product docs relate (precedence, manifesto vs depth):** [`product/vision-documents.md`](product/vision-documents.md) — read this before large edits to vision, scope, or public copy.

For **code and script layout** (not doc taxonomy), see [`meta/structure.md`](meta/structure.md).

**Sensitive business data** (revenue, detailed metrics, unpublished numbers): keep under **gitignored `private/`** — see [`meta/private-local-notes.md`](meta/private-local-notes.md).

## Top-level categories

| Path | Purpose |
| ---- | ------- |
| `decisions/` | Stable policy and architecture decisions (how we work, gates, routines). |
| `specs/` | Active implementation specs: goals, non-goals, acceptance criteria, test plan. |
| `skills/` | Portable agent skill playbooks (vendor-neutral; thin tool wrappers point back, not a policy fork). See [`skills/README.md`](skills/README.md). |
| `task-prompts/` | Execution prompts and checklists for implementation and validation tasks. |
| `runbooks/` | Operational how-tos: CI, versioning, release checklists, manual QA matrices. Optional dev-only tooling (e.g. [optional-caveman-agent-setup.md](runbooks/optional-caveman-agent-setup.md)) lives here too. |
| `product/` | Vision, scope, strategy, north-star metrics, accuracy plans. |
| `roadmaps/` | Time-phased goals across horizons (near-term and long-term); plural because multiple documents or themes are expected. See [`roadmaps/README.md`](roadmaps/README.md). |
| `business/` | Sponsorship, positioning, channel copy drafts (non-binding unless stated). |
| `security/` | Privacy baseline, license intent, upstream risk notes. |
| `sources/` | Collectors, flags, and integration notes (including backlog integrations). |
| `ideas/` | Exploratory proposals and learning notes — not final policy. **Maintainer TIL (human → agent) by month:** [`ideas/til/`](ideas/til/). |
| `contributing/` | Contributor-focused guides (e.g. [ai-assisted-work.md](contributing/ai-assisted-work.md), [agent-task-handover-prompt.md](contributing/agent-task-handover-prompt.md), [jules-finisher-agents.md](contributing/jules-finisher-agents.md)). |
| `meta/` | Repo layout ([`structure.md`](meta/structure.md)), private-business policy ([`private-local-notes.md`](meta/private-local-notes.md)), and [`documentation-structure.md`](meta/documentation-structure.md) redirect. |
| `inspiration/` | Short external links and patterns before they become specs; see [`inspiration/README.md`](inspiration/README.md). |
| `incidents/` | Postmortems and corrective actions after concrete incidents. |
| `legacy/` | Old docs kept for reference only — **not** maintained like active docs; not a curated “museum,” just stuff we do not delete yet. |
| `brand/` | Brand assets, visual identity ([`identity.md`](brand/identity.md)), and team/product [`values.md`](brand/values.md). |
| `evals/` | Golden eval and similar evaluation artifacts. |
| `live-terminal-sandbox/` | Build tracking for the public live-terminal demo. |
| `marketing/` | Marketing drafts (e.g. [DAIS Substack long-form](marketing/dais-substack-article-gittan-v3.md)). |

## Quick routing

- **Defines a current rule** → `decisions/`
- **Approved work to build** → `specs/`
- **What shipped in which version** → [`generated/release-ledger.md`](generated/release-ledger.md) (code-derived; run `python scripts/generate_release_ledger.py`)
- **Which specs are implemented right now** → [`specs/implementation-status.md`](specs/implementation-status.md) — hand-maintained and currently stale; prefer the release ledger for release-scoped questions
- **Behavior-contract format for new specs** → [`specs/behavior-contract-standard.md`](specs/behavior-contract-standard.md)
- **Source evidence roles and weighting** → [`specs/source-evidence-policy.md`](specs/source-evidence-policy.md)
- **Cursor honest evidence ceiling (no per-turn local store)** → [`specs/cursor-evidence-ceiling.md`](specs/cursor-evidence-ceiling.md)
- **Collector/source implementation contract** → [`specs/source-collector-contract.md`](specs/source-collector-contract.md)
- **Figma source (Desktop settings + optional API)** → [`sources/figma.md`](sources/figma.md)
- **Git commits on this computer** → [`sources/git-commits.md`](sources/git-commits.md)
- **Scheduled → reported time bridge (shared `reported_time` for Calendar/Toggl/Jira)** → [`specs/scheduled-reported-time-bridge.md`](specs/scheduled-reported-time-bridge.md)
- **Timelog capture health and future menu bar counter** → [`specs/timelog-health-monitor.md`](specs/timelog-health-monitor.md)
- **Local retained evidence / shadow log** → [`specs/local-evidence-shadow-log.md`](specs/local-evidence-shadow-log.md)
- **Intent capture (record user intention at moment of work)** → [`specs/intent-capture.md`](specs/intent-capture.md)
- **Activity anchor signal (preserve dir/branch/title, unified `top_signals` audit)** → [`specs/working-directory-anchor-signal.md`](specs/working-directory-anchor-signal.md)
- **Private-first vs local-first principle** → [`decisions/private-not-local.md`](decisions/private-not-local.md)
- **Mapping & signals — how to build forward (June 2026)** → [`roadmaps/mapping-signals-continuation-2026-06.md`](roadmaps/mapping-signals-continuation-2026-06.md)
- **Freelance Bridge PR #140 execution log** → [`ideas/freelance-bridge-planning-arc.md`](ideas/freelance-bridge-planning-arc.md)
- **Conversational UI / modal wall stack direction** → [`ideas/conversational-ui-stack.md`](ideas/conversational-ui-stack.md)
- **Agent-runtime integration + distribution (Hermes example)** → [`ideas/hermes-agent-distribution.md`](ideas/hermes-agent-distribution.md)
- **Triage UX design session learnings (paused)** → [`ideas/triage-design-session-learnings.md`](ideas/triage-design-session-learnings.md)
- **Real signal examples for triage grounding (Document A)** → [`ideas/triage-signal-examples.md`](ideas/triage-signal-examples.md)
- **Candidate repo agent skills** → [`specs/repo-agent-skills.md`](specs/repo-agent-skills.md)
- **Portable agent skill playbooks (product-owner, source-collector)** → [`skills/`](skills/README.md)
- **Deprecation and test weakness inventory before refactors** → [`decisions/deprecation-and-test-weakness-inventory.md`](decisions/deprecation-and-test-weakness-inventory.md)
- **Triage onboarding timestamp spike spec (S1)** → [`specs/triage-onboarding-timestamp-spike-spec.md`](specs/triage-onboarding-timestamp-spike-spec.md)
- **Classification integrity TDD spec** → [`specs/classification-integrity-tdd-spec.md`](specs/classification-integrity-tdd-spec.md)
- **Implementation checklist / agent prompt** → `task-prompts/`
- **Which task-prompts are actually built** → each spec's own `## Traceability` block (`implementation_status`) is the source of truth; [`task-prompts/implementation-status.md`](task-prompts/implementation-status.md) is a hand-maintained summary and [`generated/feature-inventory.md`](generated/feature-inventory.md) the code-derived view
- **Release 1.0 — CLI polish backlog (current focus)** → [`runbooks/cli-polish-backlog-release-1-0.md`](runbooks/cli-polish-backlog-release-1-0.md)
- **How to run CI, release, or QA** → `runbooks/` (optional **Homebrew tap** sketch for `brew install gittan`: [`runbooks/homebrew-tap.md`](runbooks/homebrew-tap.md))
- **Canonical worklog model (per-project `~/.gittan/worklogs/<project-id>.md`)** → [`runbooks/global-timelog-setup.md`](runbooks/global-timelog-setup.md) (repo `TIMELOG.md` is legacy fallback only)
- **Default feature validation loop with asciinema** → [`runbooks/asciinema-expected-outcome-loop.md`](runbooks/asciinema-expected-outcome-loop.md)
- **Repeatable onboarding demo (clean reset each take)** → [`runbooks/repeatable-onboarding-demo.md`](runbooks/repeatable-onboarding-demo.md)
- **On-stage cheat sheet (3-5 min onboarding demo)** → [`runbooks/onboarding-demo-stage-card.md`](runbooks/onboarding-demo-stage-card.md)
- **Beta onboarding path for project config friction** → [`runbooks/beta-onboarding-config.md`](runbooks/beta-onboarding-config.md)
- **Classification trust recovery playbook** → [`runbooks/classification-trust-recovery.md`](runbooks/classification-trust-recovery.md)
- **Multiple GitHub logins / Enterprise Server API host** → [`runbooks/multi-account-git-sources.md`](runbooks/multi-account-git-sources.md) (GitLab-style hosts: [`runbooks/gitlab-self-hosted-future.md`](runbooks/gitlab-self-hosted-future.md))
- **Fast project mapping (~10 min retrospective window)** → [`ideas/fast-project-mapping-playbook.md`](ideas/fast-project-mapping-playbook.md)
- **Separate `dev` vs `main` (forks / second integration branch — safe alignment, tags, handoff)** → [`runbooks/dev-main-alignment.md`](runbooks/dev-main-alignment.md) + prompt [`task-prompts/dev-main-alignment-handoff.md`](task-prompts/dev-main-alignment-handoff.md) — default upstream flow is `task/* → main` ([`BRANCH.md`](../BRANCH.md))
- **What Gittan is and should ship** → `product/` — start with [`product/vision-documents.md`](product/vision-documents.md) for hierarchy
- **Calendar time-reporter persona + "beat the parser" DoD (Robin)** → [`product/persona-robin-calendar-timereport.md`](product/persona-robin-calendar-timereport.md)
- **Calendar "beat the parser" ordered backlog (P1–P8)** → [`product/calendar-beat-the-parser-backlog.md`](product/calendar-beat-the-parser-backlog.md)
- **Mapping calendar title codes to projects (TÖ-ABC, DataForge, …)** → [`sources/calendar-title-code-mapping.md`](sources/calendar-title-code-mapping.md)
- **Calendar time-reporting onboarding (zero-export, end-to-end)** → [`runbooks/calendar-time-report-onboarding.md`](runbooks/calendar-time-report-onboarding.md)
- **Canonical CLI language vs demo subset** → [`product/cli-command-map.md`](product/cli-command-map.md)
- **Values, culture, what we won’t do (public / contributors)** → [`brand/values.md`](brand/values.md)
- **TIL the maintainer taught the agent (by month, short bullets)** → [`ideas/til/`](ideas/til/) (see `AGENTS.md` → *Maintainer TIL*)
- **Phrasing work for agents (external patterns, reduce misreads)** → [`inspiration/effective-commands-for-agents.md`](inspiration/effective-commands-for-agents.md)
- **Committed timeline / milestones (short or long horizon)** → `roadmaps/`
- **Fundraising / positioning copy** → `business/`
- **Privacy and licensing posture** → `security/`
- **How data enters the tool** → `sources/`
- **Exploratory only, team-lexicon (människa–agent, inkl. TIL)** → `ideas/` (t.ex. [`ideas/team-lexicon.md`](ideas/team-lexicon.md))
- **Current triage onboarding spike (top-sites + timestamp)** → [`ideas/triage-onboarding-spike-2026-04.md`](ideas/triage-onboarding-spike-2026-04.md)
- **Future GSD-inspired session intent layer** → [`ideas/session-intent-gsd-inspired.md`](ideas/session-intent-gsd-inspired.md)
- **No longer current but you still want the file in-repo** → `legacy/`

## Naming

- Prefer **kebab-case** file names.
- Keep tooling-standard root filenames (`README.md`, `CHANGELOG.md`, `AGENTS.md`, etc.) unchanged at repo root.

## Code and CLI

User-facing strings in the codebase should **not** embed `docs/legacy/` paths. Use `runbooks/`, `decisions/`, `specs/`, or `product/` instead; link to `legacy/` only from prose docs when history matters. See `AGENTS.md` → *Documentation paths in code*.

## Legacy pointer

Older references to `docs/documentation-structure.md` still resolve via [`meta/documentation-structure.md`](meta/documentation-structure.md); that file redirects here.

Only **`README.md`** should live at the `docs/` root; everything else belongs in a subfolder.
