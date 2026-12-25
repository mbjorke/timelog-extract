<div align="center">

<img src="https://raw.githubusercontent.com/mbjorke/timelog-extract/main/docs/brand/marks/bee.svg" width="128" height="128" alt="Gittan bee logo" />

# Gittan

### Timelog Extract

**Local time reports from how you actually work.**

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue?style=for-the-badge)](LICENSE)
[![PyPI package](https://img.shields.io/badge/pypi-timelog--extract-006DAD?style=for-the-badge&logo=pypi&logoColor=white)](https://pypi.org/project/timelog-extract/)

[![Greptile: The War on Bugs](https://www.greptile.com/badge.svg)](https://www.greptile.com/?utm_source=oss_badge&utm_medium=readme&utm_campaign=greptile_for_open_source)

</div>

Your day leaves traces—IDE, browser, mail, commits, worklog. **Gittan** turns those signals into **project hours** and optional **invoice PDFs**, without sending your raw activity to our servers by default. Everything runs **local-first**; you stay in control.

---


## Install

The fastest path is the one-line installer. It uses [pipx](https://pypa.github.io/pipx/) if you have it and Python 3.10+, otherwise [uv](https://docs.astral.sh/uv/), which brings its own Python. A new Mac needs nothing installed first:

```bash
curl -fsSL https://gittan.sh/install | bash
gittan serve   # opens in your browser
```

Upgrading (including after a stale Anaconda / old `pip --user` install wins on PATH) — same command; the installer removes shadowing copies by default:

```bash
curl -fsSL https://gittan.sh/install | bash
hash -r && gittan -V
```

Prefer the manual steps? With Python 3.10+, install with **pipx** directly:

```bash
python3 -m pip install --user pipx
python3 -m pipx ensurepath
# open a new shell, then:
pipx install timelog-extract
gittan -V
```

<details>
<summary><b>Other install paths</b></summary>

**Avoid bare `pip install -U timelog-extract`** unless you know which Python it hits. On Python 3.9, pip silently installs the last 3.9-compatible release (**0.3.0**) instead of current (3.10+). Prefer the installer or pipx above.

**`pip install --user`** (Python 3.10+ only) — scripts may land outside your default PATH. Add the user-level `bin` for that Python install (OS-specific; `python3 -m site --user-base` helps locate it), or run **`gittan doctor`** after install for hints.

```bash
python3 -m pip install --user timelog-extract
```

**Virtualenv**

```bash
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install timelog-extract
```

**From source**

```bash
git clone https://github.com/mbjorke/timelog-extract.git
cd timelog-extract
python3 -m pip install -e .
gittan -V
```

**Homebrew** (macOS): `brew install mbjorke/tap/gittan`. Maintainer notes: [`packaging/homebrew/README.md`](packaging/homebrew/README.md).

Maintainers: release steps — [`docs/runbooks/versioning.md`](docs/runbooks/versioning.md). When this install script changes, mirror it to [`gittan-home`](https://github.com/mbjorke/gittan-home) as `install` so `https://gittan.sh/install` updates.

</details>

---

## First run

Use a git checkout (usually the **repo root**) and lock your worklogs to per-project files:

1. **`gittan doctor`** — see what collectors can see on this machine.  
2. **`gittan setup`** — wire optional hooks and `timelog_projects.json` (`--dry-run` / `--interactive` if you want previews).  
3. **`gittan report --today --source-summary`** — your first real report from real traces.

**Projects config default path** (`--projects-config` when omitted):

1. **`GITTAN_PROJECTS_CONFIG`** if set (full path to config file).  
2. Else **`$GITTAN_HOME/timelog_projects.json`** if `GITTAN_HOME` is set.  
3. Else the canonical file under the Gittan home directory (`gittan config path` shows the exact path; same target when the file does not exist yet).  
4. Else the per-user profile home fallback if that older file exists.

Resolution does **not** depend on the current working directory. A stray home-directory or repo-local copy is ignored (with a warning on `gittan report` / `gittan doctor`). Use `--projects-config` only for demos or deliberate overrides.

You usually do not need to set any env vars; check the active path with `gittan config path`.

**`GITTAN_HOME` is the whole data directory**, not just the config lookup. When it is set, *every* local store moves with it: the observed cache, the evidence store and its spool, reported time, intent bindings, and the paths the global commit hook reads and writes. Nothing is left behind in `~/.gittan`. That makes it a real sandbox — point it at a temp directory and a run cannot touch your live data:

```bash
export GITTAN_HOME="$(mktemp -d)"
cat > "$GITTAN_HOME/timelog_projects.json" <<'EOF'
{"projects": [{"name": "project-alpha", "match_terms": ["alpha"]}], "worklog": "TIMELOG.md"}
EOF
gittan report --today --screen-time off
```

Default config resolution already looks under `$GITTAN_HOME`, so there is no `--projects-config` and no path back to your live directory. Copy a real config into the sandbox only if you need your own project list for the experiment.

This matters most for the observed cache, whose merge is keep-max: a run can only raise a stored value, so there is no undo for a run that wrote where it should not have.

`GITTAN_HOME` must be an **absolute** path (a leading `~` is expanded, surrounding whitespace ignored). A relative value is refused with an error rather than guessed: your shell and the git commit hook run from different working directories, so a relative path would name two different places. Gittan will not fall back to `~/.gittan` in that case either, because silently using your real data when you asked for a sandbox is the one mistake this variable exists to prevent.

**Worklog model (locked standard):**

- Primary: per-project files in `~/.gittan/worklogs/<project-id>.md`.
- Store each path in that project profile as `"worklog"` inside `timelog_projects.json`.
- Legacy fallback: repo-local `TIMELOG.md` remains supported for compatibility, but is not the recommended default.

**Legacy fallback resolution order** (same order as [`AGENTS.md`](AGENTS.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md)):

1. **`--worklog PATH`** if you pass it.  
2. Else the top-level **`worklog`** field in `timelog_projects.json`, if set.  
3. Else **`TIMELOG.md` in the current working directory**, if that file exists.  
4. Else **`<current_repo_root>/TIMELOG.md`**, with `<current_repo_root>` from Git (`git rev-parse --show-toplevel`) when you are inside a repository, otherwise the current directory.

---

## Commands you’ll use

| Goal | Command |
|------|---------|
| Interactive report (asks for dates if you omit them) | `gittan report` |
| Today / last week / range | `gittan report --today` · `--last-week` · `--from YYYY-MM-DD --to YYYY-MM-DD` |
| Map new remotes + URL hosts to projects | `gittan review` (or `gittan review --json` for read-only candidates) |
| Clean up uncategorized time (legacy) | `gittan review --uncategorized` |
| Quick totals | `gittan status --today` |
| Collector status | `gittan sources` |
| Edit project rules | `gittan projects` |
| Show active config path/source | `gittan config path` |
| Repo-wide git → worklog hooks | `gittan setup-global-timelog` |

**JSON / HTML export** (for scripts or archiving):

```bash
gittan report --today --format json
gittan report --from YYYY-MM-DD --to YYYY-MM-DD --format json --json-file out/truth.json --report-html out/report.html
```

`out/` is local output (gitignored by default). **Optional GitHub activity:** set `GITHUB_USER` / `--github-user`, optional `GITHUB_TOKEN` — details in [`docs/sources/sources-and-flags.md`](docs/sources/sources-and-flags.md).

---

## Timelog vs config

| | |
|--|--|
| **Per-project worklogs (`~/.gittan/worklogs/<project-id>.md`)** | Primary standard; each profile in `timelog_projects.json` should carry explicit `"worklog"` path. |
| **`TIMELOG.md`** | Legacy fallback (compatibility only); still supported for existing setups. |
| **`timelog_projects.json`** | Machine rules; **back it up**. Setup writes timestamped backups before replacing broken JSON. |

---

## Troubleshooting

| Symptom | Where to look |
|--------|----------------|
| `gittan` not found | PATH (pipx `~/.local/bin`, or pip `--user` bin); then **`gittan doctor`**. |
| `gittan -V` shows an old version after upgrade | Another install earlier on PATH (Anaconda / old pip). Re-run `curl -fsSL https://gittan.sh/install \| bash` (cleans shadows by default), then `hash -r && gittan -V`. |
| No events / empty sources | [`docs/sources/sources-and-flags.md`](docs/sources/sources-and-flags.md) |
| Bad or missing config | `gittan setup` · backups `timelog_projects.backup-*.json` |
| Permissions / paths | `--worklog`, browser DB access, Mail / Screen Time |
| Global hooks | [`docs/runbooks/global-timelog-setup.md`](docs/runbooks/global-timelog-setup.md) |

---

## Documentation

Layered docs so you can go shallow or deep:

- **Find any category of doc** — [`docs/README.md`](docs/README.md) is the map.  
- **See how vision, scope, and metrics fit together** — [`docs/product/vision-documents.md`](docs/product/vision-documents.md).  
- **Ask about your hours in Claude or Cursor** — `gittan mcp-setup`, see [`docs/runbooks/gittan-mcp.md`](docs/runbooks/gittan-mcp.md).  
- **Use the Cursor companion (optional)** — [`cursor-extension/README.md`](cursor-extension/README.md).  
- **Call the same engine from a script** — `python3 scripts/run_engine_report.py --today --pdf`.

---

## Contributing · tests · license

If you want to change the tool, **start with [`CONTRIBUTING.md`](CONTRIBUTING.md)** — it covers branch names, **English** PR titles and descriptions, and what to run locally before review.

- **Branch like this:** short-lived `task/<scope>` from **`main`**, then open a PR — spelled out in [`BRANCH.md`](BRANCH.md).  
- **Understand CI:** what GitHub runs on every push is in [`docs/runbooks/ci.md`](docs/runbooks/ci.md).  
- **Match CI before you push:** `bash scripts/run_autotests.sh` from the **repository root**.  
- **Deeper rules for humans and agents:** [`AGENTS.md`](AGENTS.md) — timelog policy, push gates, review cadence.  
- **License:** [GNU GPL-3.0-or-later](LICENSE) — copyleft; share improvements on the same terms.  
- **What shipped when:** [`CHANGELOG.md`](CHANGELOG.md).  
- **Logos, favicon, social preview:** [`docs/brand/README.md`](docs/brand/README.md) for maintainers building assets from canonical marks.

---

## Feedback

**Questions and rough edges** → [GitHub Discussions](https://github.com/mbjorke/timelog-extract/discussions). **Bugs you can reproduce** → [Issues](https://github.com/mbjorke/timelog-extract/issues).
