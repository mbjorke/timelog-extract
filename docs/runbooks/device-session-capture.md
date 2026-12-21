# Runbook: capture session evidence from another device

Status: active
Last updated: 2026-12-21
Spec: `docs/task-prompts/device-session-capture-task.md`

Use this when work happened somewhere other than your main machine — a cloud
session, a second laptop, a borrowed machine — and you want those hours in the
ledger instead of losing them.

## On the device that did the work

```bash
gittan capture --dry-run          # what would be captured, writes nothing
gittan capture                    # append to this device's ledger
```

Three surfaces are captured by default: `claude-code` (Claude Code transcripts),
`desktop-code` (Claude Desktop in Code mode), and `cursor` (Cursor composer /
workspace sessions). All three carry a repo or workspace anchor, so the work
attributes itself. Narrow the run with `--source`, repeatable:

```bash
gittan capture --source desktop-code
gittan capture --source cursor
```

An unknown name lists the valid ones, and every run prints which sources actually
contributed — so "0 events" never leaves you guessing which surface was empty.

If that device keeps its own ledger (your second laptop), you are done.

If it does **not** — a cloud container is reclaimed when the session ends —
export instead, and move the file off the device before it disappears:

```bash
gittan capture --device claude-web --export ~/session-2026-07-25.jsonl
```

`--device` is free text; it labels the evidence. Keep labels **unique** across
machines that share one data repo — a collision puts two devices in the same
month file and reintroduces merge breakage. The default is the host name, which
for a container is a random string — naming it yourself makes the ledger readable
later.

## Automatic capture in cloud sessions

A cloud session's container is reclaimed when the session ends, and nobody
remembers to run `gittan capture --export` from a phone. The hook script
`scripts/hooks/claude_cloud_capture.sh` does it for you: after each turn it
captures the session and pushes it to your private data repo, where your main
device picks it up with a normal `git pull` (evidence is filed per device, so
there is nothing to merge).

It does nothing unless all of these hold, so it is safe to install broadly:

- the session is a Claude Code cloud session (`CLAUDE_CODE_REMOTE=true`);
- `GITTAN_HOME` points at a git clone of your private data repo;
- `"shadow_log": "on"` in that repo's config (capture runs with `--if-enabled`).

Set it up once in the cloud environment:

1. Make the private data repo reachable from the environment, so the session can
   clone and push it.
2. In the environment's setup script, install Gittan, clone the data repo, and
   register the hook:

   ```bash
   pip install timelog-extract
   git clone https://github.com/<you>/<private-data-repo> ~/.gittan
   curl -fsSL https://raw.githubusercontent.com/mbjorke/timelog-extract/main/scripts/hooks/claude_cloud_capture.sh \
     -o ~/claude_cloud_capture.sh
   # Merge the two hooks into any existing settings instead of replacing them.
   python3 - <<'PY'
   import json, pathlib
   p = pathlib.Path.home() / ".claude" / "settings.json"
   p.parent.mkdir(parents=True, exist_ok=True)
   s = json.loads(p.read_text()) if p.exists() else {}
   cmd = "GITTAN_HOME=~/.gittan bash ~/claude_cloud_capture.sh"
   for event in ("Stop", "SessionEnd"):
       groups = s.setdefault("hooks", {}).setdefault(event, [])
       mine = [h for g in groups for h in g.get("hooks", []) if h.get("command") == cmd]
       if not mine:
           mine = [{"type": "command", "command": cmd}]
           groups.append({"hooks": mine})
       if event == "SessionEnd":
           # SessionEnd hooks get 1.5 s by default. Give this hook 120 s; Stop
           # keeps its own (longer) default untouched.
           for hook in mine:
               hook["timeout"] = max(int(hook.get("timeout", 0)), 120)
   # Hook timeouts raise the shared SessionEnd budget only up to 60 s; the rest
   # comes from this variable. Raise it to 120 s, never lower a longer one.
   env = s.setdefault("env", {})
   budget = env.get("CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS", "0")
   env["CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS"] = str(max(int(budget) if str(budget).isdigit() else 0, 120000))
   p.write_text(json.dumps(s, indent=2))
   PY
   ```

Every container shares one host name, so the device label is
`claude-cloud-<session id>` (from the hook payload) unless you set `GITTAN_DEVICE`.
Only the `evidence/` folder is committed; a commit that failed to push is
retried on the next run. A `Stop` run is
skipped if the last one was under 5 minutes ago (`GITTAN_CLOUD_CAPTURE_MIN_SECONDS`);
`SessionEnd` always runs. Its time budget is short by default, so the snippet sets
a 120 s hook timeout and `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS=120000` (raising,
never lowering, values already there); check
once in a real cloud session that the final push completes.
With `shadow_log` off the hook publishes nothing, not even commits an earlier run
could not push. The hook never fails the session: a missing binary, a
failed capture or a failed push is printed to stderr and the turn goes on.

## On your main device

```bash
gittan evidence --import ~/session-2026-07-25.jsonl
gittan evidence                   # confirm: record count, chain integrity
```

Import is idempotent. Running it twice, or importing an export that overlaps one
you already merged, appends nothing the second time — the report tells you how
many were already present.

## Reading a transcript from a mounted or copied home

`--home` points capture at a different home directory, so you can capture from a
backup, a mounted volume, or a copied `~/.claude` tree:

```bash
gittan capture --home /Volumes/backup/home-old --device old-laptop
```

## Sharing one `~/.gittan` repo across devices

If your devices share the `~/.gittan` data repo (see
`docs/runbooks/gittan-data-autocommit.md`), you may not need export/import at
all — commit and pull instead. Evidence is filed per device
(`2026-07.laptop.jsonl`, `2026-07.phone.jsonl`) when those labels stay distinct,
so two devices do not write the same file and git has nothing to merge.

`gittan capture` defaults include **Cursor** as well as Claude Code / Desktop
Code (`--source cursor` to limit). Report project/session labels append a short
device list only when **two or more** devices contributed to that project in the
window (`project-alpha (Mac, iPhone)`); a single-device day stays quiet. Billing
project keys are unchanged.

If you have an **older store** where both devices appended to one `2026-07.jsonl`
and git merged them, the hash chain is broken even though every record is real.
Fix it once:

```bash
gittan evidence              # Chain integrity: BROKEN
gittan evidence --repair     # re-links chains, drops duplicates
gittan evidence              # Chain integrity: OK
```

Repair never drops a unique observation, and running it twice changes nothing.

## Phone and web sessions (Claude Code in the cloud)

A Claude Code session started from the Claude iPhone app, claude.ai/code or the
desktop app runs in a cloud container. Measured on 2026-12-20, none of them had
reached the ledger: `~/.gittan/evidence` held only Mac device files, an iPhone
session on 2026-10-24 (12 typed messages, 17:45–18:33 local) had zero records,
the cloud environment had no setup script (so the hook above was never
installed), and a project-thread container did not even write a transcript to
`~/.claude/projects` for `gittan capture` to read.

The record that does exist is server-side: every message you type into a cloud
session is stored with its time and the client it came from
(`client_platform`: `ios`, `web`, ...). The sync below copies only those three
facts, plus the session's repo, into the data repo. Message text and session
titles are never copied.

**How it flows**

1. A scheduled cloud task (every few hours) lists the account's Claude Code
   sessions updated since its last run, reads each one's transcript pages, and
   keeps one line per typed message:
   `{"at": "...Z", "session": "session_01...", "platform": "ios", "repo": "owner/name"}`.
   `scripts/cloud_sessions_append.py --from-events PAGE --session ID --repo R`
   does the extraction from a saved page and appends to
   `cloud-sessions/YYYY-MM.jsonl` in a clone of the data repo, skipping turns
   already on file. The task commits only `cloud-sessions/` and pushes.
2. On the Mac, `scripts/gittan_data_autocommit.sh` with
   `GITTAN_AUTOCOMMIT_PUSH=1` now pulls (`--rebase --autostash`) before it
   commits, so the new files arrive within one timer tick. Nothing else writes
   `cloud-sessions/`, so the rebase has nothing to merge.
3. The `Claude Code (cloud)` source reads `cloud-sessions/*.jsonl` like any other
   local source: one event per typed message, project from the repo, device
   label `iPhone` / `web`. It shows in `gittan report` and in hive with no
   replay flag. `gittan doctor` shows how many turns are synced and the newest.

Hours are conservative by design: only the moments you typed count, merged into
sessions by the usual gap rule. Time the agent worked while you were away is not
yours to bill and is not counted.

**Still not covered:** plain chats in the Claude mobile app (not Claude Code).
They have no repo and no transcript this sync can read; see intent capture.

### Claude project threads and the project chat

A claude.ai project runs its chat and each thread as a cloud session too, but
those sessions are hidden from the session list above and write no transcript
for `gittan capture`. Measured 2026-12-21: the project itself is readable from
any of its own threads (the chat and every thread, each message with the
server's `created_at` and its author), so the scheduled sync, which runs as a
thread of the project, reads it there:

1. `list_threads` for the threads active since the last run, then `read_thread`
   for each and `read_project_chat` for the chat, each page saved to a file.
2. `scripts/cloud_sessions_append.py --from-project PAGE --session <thread id or
   project id> --project "<project name>" --title "<thread title>"
   --author-id <operator>` keeps one line per message the operator wrote:
   `{"at", "session", "platform": "", "project", "title", "message", "repo"}`.
   Message text is never written. The thread title is, because it is what an
   invoice line needs to say what the time was for (operator decision,
   2026-12-21). `repo` is `--repo`, else the repository the thread's own PR and
   issue links point at most often; the chat usually has none.
3. Threads go before the chat: a thread's first message also sits in the chat,
   and the `message` id keeps it counted once, under the thread's title. If the
   chat copy was filed first (the thread appeared between two runs), the thread
   copy is still appended and the report prefers it.
4. If any page given to one call cannot be read (truncated, unknown format),
   the script appends nothing and exits 2 with `"unreadable": [...]`, so the
   sync refetches those pages and does not move its chat cursor.

`at` is always the server's timestamp in UTC, never the clock of the container
running the sync, so a message sent at 18:19:55 Helsinki time is the event at
16:19:55Z. The report shows `Claude project · <project> · <repo> · <title>`,
classified by the repo, else by the Claude project's name, and every event
carries its `session` anchor so `gittan intent` can rebind a thread that lands
on the wrong customer.

**Device.** The chat UI does not show which device a message came from, but the
session behind a thread (and the chat's own session) does: each wake it receives
lists the operator's messages by id with a note like `Sent from: iOS app`. Save
that session's `list_events` pages (`kinds: ["user"]`) and pass them with
`--platforms-from FILE` (repeatable): the turns then carry `platform: "ios"` and
the report says `Claude project from iPhone`. The chat's session is rebuilt now
and then (the current one is any thread session's `parent_session_id`), so a
chat message older than the current chat session keeps an empty platform.

The same harness stamps its own seed messages with `client_platform:
"claude-in-hearth"`; `--from-events` ignores those, so a project session read
that way never counts a message nobody typed.

### Behavior Contract

```gherkin
Feature: Phone and web Claude Code sessions reach the report

  Scenario: A typed message from the iPhone becomes an attributed event
    Given cloud-sessions/2026-10.jsonl holds a turn at 2026-10-24T16:23:18Z from platform "ios" in repo "mbjorke/timelog-extract"
    And a project profile matches "mbjorke/timelog-extract"
    When gittan report runs for 2026-10-24
    Then a "Claude Code (cloud)" event at that time is attributed to that project
    And its detail reads "Claude Code session from iPhone · mbjorke/timelog-extract"

  Scenario: Message text never reaches the report
    Given a turn line or transcript page that carries message text or a title
    When the sync extracts turns or the collector reads them
    Then only time, session id, platform and repo are kept

  Scenario: Re-running the sync appends nothing
    Given the sync already appended a window
    When it runs again over the same window
    Then no new lines are written

  Scenario: A message in a Claude project thread becomes an event with its title
    Given the operator wrote in thread "Log project thread sessions in Gittan" of project "Gittan Masterplan" at 2026-12-21T16:13:48Z
    And the thread's PR links point at "mbjorke/timelog-extract"
    When the sync appends that thread and then the project chat
    Then cloud-sessions/2026-12.jsonl holds one line for that message, with the title and no message text
    And the report shows it as "Claude project · Gittan Masterplan · mbjorke/timelog-extract · Log project thread sessions in Gittan"

  Scenario: Project time uses the server clock
    Given the operator sent a chat message at 18:19:55 Europe/Helsinki
    When the sync appends the project chat
    Then the event is at 2026-12-21T16:19:55Z whatever the sync container's clock says

  Scenario: The Mac picks up synced turns without a local change
    Given the cloud sync pushed cloud-sessions/2026-12.jsonl
    And nothing changed in the Mac's data dir
    When the autocommit timer runs with GITTAN_AUTOCOMMIT_PUSH=1
    Then the file is in the Mac's data dir
```

## When a session has no project

Some sessions carry hours but nothing that says whose work it was — a chat with no
repo and no working directory. Rather than adding a `match_term` (a rule that then
matches every future event containing that text), bind the session itself:

```bash
gittan intent                       # walks today's unattributed sessions and asks
gittan intent --list                # current bindings, newest first
gittan intent --set abc123="Customer X"   # non-interactive
```

The answer goes to `~/.gittan/intent-capture.jsonl`, append-only, inside the data
repo you already commit. Re-answering appends a new record and the later one wins,
so the history of what you decided when stays readable. A bound row shows up in
the report under that project, and carries `project_from: intent` so you can tell
a decision from a text match later.

Only sessions Gittan captured can be asked about — the mobile app still leaves
nothing to bind.

## What this does and does not cover

- **Covers:** Claude Code CLI session transcripts, Claude Desktop Code mode, and
  Cursor sessions on any device you can run `gittan` on, including cloud
  containers.
- **Which surface to work in, if the hours are billable:** Claude Code, Claude
  Desktop **Code mode**, and Cursor all carry a repo or workspace anchor, so the
  work attributes itself. Desktop **plain chat** gives correct hours but lands on
  `Uncategorized` unless you happen to type the project name. Measured in
  `docs/evals/claude-surface-attribution-measurement.md`.
- **Also covers:** Claude Code sessions started from the iPhone app, the web or
  the desktop app, through the cloud sync (see "Phone and web sessions").
- **Does not cover:** plain chats in the Claude mobile app. They leave no local
  artifact on any device you control, so there is nothing to read. That gap needs intent capture
  (`docs/specs/intent-capture.md`), not this command.
- **Never duplicates:** an event's identity is source + timestamp + detail, not
  the device that saw it, so the same session captured on two devices lands as
  one record.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `Events found: 0` | No transcripts in that window under the chosen `--home`. Check the date range and the path. |
| `no such export file` | `--import` path is wrong, or the file never left the device that wrote it. |
| Import appends 0 every time | Expected when the records are already in the ledger — check `gittan evidence` for the record count. |
| `--export` and `--erase` rejected together | The `evidence` data controls are mutually exclusive by design; run one at a time. |
