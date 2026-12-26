# `gittan serve`: the local bridge for the Gittan web view

The web view (gittan-hive) can be opened in any browser. It reads and edits
your Gittan data through `gittan serve`, which runs on your own machine and
listens on `127.0.0.1` only. Hours, project rules, customers and keys stay on
the machine.

```bash
gittan serve                                   # http://127.0.0.1:8787
gittan serve --allow-origin https://hive.example.com   # a hosted web view
```

## Open the web view at one address

`gittan serve` can hand out the web view itself, so http://127.0.0.1:8787 is
the whole app and the page and the bridge share an origin (no `--allow-origin`).

Run `gittan serve` and open http://127.0.0.1:8787. The first time, when
`~/.gittan/hive` has no built web view, `gittan serve` finds your gittan-hive
(briox-buddy) clone and builds it there in the background (`npm install`, then
`npm run hive:install`); the page says so and opens the app when it is ready.
It looks, in order, at `--hive-src DIR` (remembered in `~/.gittan/serve.json`),
`GITTAN_HIVE_SRC`, `hive_source` in `~/.gittan/serve.json`, and `gittan-hive`
or `briox-buddy` under the usual code folders in your home directory
(`~/Workspace/Project`, `~/Projects`, `~/code`, `~/src`, ...). A folder counts only if
its `package.json` has a `hive:install` script. Node.js (npm) must be installed.

To update the web view later, run `npm run hive:install` in your clone and
reload the page. It installs into `~/.gittan/hive` (or `$GITTAN_HOME/hive`).
The build holds no personal data.

`--ui DIR` serves another built copy instead; a `DIR` without `index.html` is
refused at start. Without a built copy, `/` is a short status page that says
how to install it. The folder is checked on each request, so installing it
while `gittan serve` runs works on reload. Only regular, non-hidden files inside
the folder are served (symlinks are resolved and checked); app paths get
`index.html`, missing files under `/assets/` are 404.

## Running it twice

If the port is already taken by an earlier `gittan serve` (another terminal, an
older version), a new run replaces it: it confirms the listener with `lsof`
and `ps`, sends it SIGTERM, and listens in its place. A current `gittan serve`
then stops taking requests and lets a save or NoCFO draft in flight finish
(up to 120 s) before it exits. A port held by any other program is left alone,
and the message suggests `--port`. Without `lsof`, nothing is stopped and the
message says to restart the earlier one by hand.

`GET /__gittan/health` answers in a browser too: `{"ok": true, "gittan": "<version>", "pid": <pid>}`.

## Origins

Pages on this machine (`http://localhost:*`, `http://127.0.0.1:*`) may always
call the bridge. A hosted web view must be named with `--allow-origin` (or
`GITTAN_SERVE_ORIGINS=https://a,https://b`); every other page gets 403.

## Routes (POST, JSON body)

| Route | Body | Runs |
| --- | --- | --- |
| `/__gittan/health` | `{}` (GET works too) | version and pid |
| `/__gittan/billing` | `{}` | customers + project-to-customer map (`billing.json` shape) |
| `/__gittan/report` | `{}` or `{"from":"YYYY-MM-DD","to":"YYYY-MM-DD","refresh"?:true}` | `gittan report` as JSON (last 90 days when the dates are omitted). Includes `--calendar-source on --calendar-names …` automatically when configured via `GITTAN_CALENDAR_NAMES`, `~/.gittan/calendar-names`, or `calendar_names` in `timelog_projects.json`. A report up to 30 s old is answered as is; an older one is answered at once while a fresh one is built in the background (`refreshing: true`, `ageSeconds`). Passing `"refresh": true` bypasses memory and disk caches to collect fresh data immediately (used by the Sync button). Responses also include `syncSources` (read-only list of detected/configured systems on this machine). The last report is kept in the computer's cache folder (`~/Library/Caches/gittan/serve/` on a Mac, `~/.cache/gittan/serve/` on Linux, `$GITTAN_HOME/cache/serve/` when that is set; mode 600, local only), so the first load after a restart shows it at once; `gittan serve` also starts building a new one as it starts. Days that ended more than two days ago are read from `days.sqlite3` in the same cache folder (`--stored-days on`), and read anew at least once a week and when project rules change. It holds traces, so it is never in `~/.gittan` unless `$GITTAN_HOME` points there. If that build fails, the next answer keeps the older hours and says why once (`refreshError`). Saving projects or reported hours clears both. |
| `/__gittan/projects` | `{"action": "show"}` / `{"action": "set", ...}` | `gittan projects-show` / `projects-set` |
| `/__gittan/customers` | `{"action": "show"}` / `{"action": "set", ...}` | `gittan customers-show` / `customers-set` |
| `/__gittan/calendars` | `{"action": "show"}` / `{"action": "set", "calendars": [{"title": "Tid", "role": "primary_claim"}, {"title": "Möten", "role": "scheduled_context"}]}` | Calendars in the local macOS Calendar store (Google/iCloud synced to the Mac included) with event counts for the last 30 days, and which ones reports use. `set` writes `~/.gittan/calendar-names` (only known titles; an empty list removes the file) and clears the report cache. `GITTAN_CALENDAR_NAMES` still wins (`source: "env"`). |
| `/__gittan/nocfo-credentials` | `{"action": "show"}` / `{"action": "set", "apiToken"?: "...", "business"?: "slug"}` / `{"action": "clear"}` | NoCFO keys from hive's Inställningar, saved in `~/.gittan/nocfo.json` (mode 0600, atomic). `set` and `clear` are refused (403) from any page except hive served by this `gittan serve` (its own port) or an `--allow-origin` origin; other loopback pages may only `show`. Answers never contain the token: `configured`, `missing`, `tokenSource` (`flag`/`env`/`gittan`/`nocfo_cli`), `storedToken`, a 3-character `storedBusinessHint`. Read by every NoCFO command after flags and env vars, before `nocfo auth`'s own store. |
| `/__gittan/nocfo-options` | `{}` | NoCFO contacts (`id`, `name`, `missingFields`) and products (`id`, `name`, `unit`, `price` without VAT) to link a customer by name. Read-only. `ok: false` with `code` `missing_credentials` or `nocfo_read_error` (plus `httpStatus`). |
| `/__gittan/integration-keys` | `{"action": "show"}` / `{"action": "set", "service": "jira", "baseUrl"?: "https://team.atlassian.net", "email"?: "...", "apiToken"?: "..."}` / `{"action": "set", "service": "toggl", "apiToken"?: "...", "workspaceId"?: "123"}` / `{"action": "set", "service": "cursor", "apiToken": "..."}` / `{"action": "set", "service": "slack", "apiToken": "..."}` / `{"action": "clear", "service": ...}` | Jira, Toggl, Cursor/Grok cloud agent and Slack keys from hive's Inställningar, saved in `~/.gittan/integrations.json` (mode 0600, atomic; a store it refuses to read is never overwritten). Same origin rule as `nocfo-credentials` for `set`/`clear`. Answers per service: `configured`, `missing`, `stored` (field names), `fromEnv`, and only non-secret values (`base_url`, `email`, `workspace_id`). Collectors read it after flags and env vars (`JIRA_*`, `TOGGL_*`, `SLACK_USER_TOKEN` / `SLACK_API_TOKEN`). |
| `/__gittan/toggl-entries` | `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "refresh"?: true}` (at most 62 days) | The person's own Toggl entries touching those days, read-only, so hive can show what is missing in Toggl. Each entry: `start`, `end` (local wall time), `seconds`, `running`, `project`, `client`, `gittanProjects` (via `toggl_project_id`), `fromGittan` (added by `toggl-add`, or by `gittan toggl-sync` at a made-up start time). Never the description. Needs only the API token. Kept in memory for 10 minutes (1 with `refresh`), since Toggl allows 30 of these requests an hour. `ok: false` with `code` `missing_credentials`, `rejected`, `quota` (plus `retryAfterSeconds`), `too_old` (Toggl hands out about three months; plus `availableFrom`, the first whole day, when Toggl names it) or `unreachable`. |
| `/__gittan/toggl-projects` | `{}` | Active projects in the saved Toggl workspace (`id`, `name`, `client`) and `linked`: Gittan project name to `toggl_project_id`. Read-only. Needs the API token and the workspace id. `ok: false` with `code` `missing_credentials`, `missing_workspace`, `rejected`, `refused` (workspace or project gone), `quota` or `unreachable`. |
| `/__gittan/toggl-add` | `{"action": "add", "items": [{"project", "togglProjectId", "start", "end", "seconds", "description"}]}` (at most 40, local wall time) or `{"action": "undo", "opId"}` | Writes to Toggl. Reads Toggl first and leaves out rows a timer already covers. Answers `opId`, `added` and `skipped` (positions in `items`) and `stopped` (why the rest was not tried, or null; `not_undoable` means the last row in `added` is in Toggl but could be neither logged nor removed). `opId` is null when nothing can be undone. Entries are tagged `gittan` and logged in `~/.gittan/toggl_oplog.jsonl`, so `undo` or `gittan toggl-sync --rollback <opId>` removes them. The chosen project is saved as `toggl_project_id`, after a backup of the config. |
| `/__gittan/github-accounts` | `{"action": "show"}` / `{"action": "set", "login": "name", "apiToken"?: "..."}` / `{"action": "clear", "login": "name"}` | GitHub accounts from hive's Inställningar, saved in `~/.gittan/github.json` (mode 0600, atomic). Same origin rule as `nocfo-credentials` for `set`/`clear`. Answers list `accounts` (`login`, `hasToken`, `fromEnv`), never a token. Reports read them together with `GITHUB_USER`. |
| `/__gittan/cloud-automations` | `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}` | Cursor/Grok cloud agents that a program started (see `docs/runbooks/cloud-agents.md`), never part of the hours. `runs`: `project`, `name`, `repo`, `start` (local time), `seconds` the agent worked (null while unknown). Reads what the last report stored. |
| `/__gittan/lovable-account` | `{"action": "show"}` / `{"action": "connect"}` / `{"action": "count", "project": "<id>", "counts": true}` / `{"action": "clear"}` | The person's own Lovable account. `connect` answers with `url` to open in the browser; ask `show` until `connecting` and `reading` are false (`error` says why it failed). Same origin rule as `nocfo-credentials` for everything but `show`. Answers list `projects` (`id`, `name`, `workspace`, `owned`, `counts`, `prompts`), never a token. See `docs/runbooks/lovable-account.md`. |
| `/__gittan/connection-check` | `{"service": "nocfo" \| "jira" \| "toggl" \| "cursor"}` / `{"service": "github", "login": "name"}` | Asks the service, read-only, whether the key in use works. `state`: `ok`, `public_only` (GitHub without a token), `rejected`, `not_found` (key works, wrong business/site/workspace/user), `other_account` (GitHub token of another login, in `actualLogin`), `no_private_access` (GitHub token that may not read the account's events), `no_plan` (cloud agents need a paid plan), `unreachable`, `missing`; plus `httpStatus` when there was one. |
| `/__gittan/onboard` | `{"action": "status", "repos"?: false}` / `{"action": "apply", "customer": "...", "project"?: "...", "hourlyRate"?: 95, "repos"?: ["owner/name"], "terms"?: ["word"], "dryRun"?: true}` | `gittan onboard --json`: first-run guide in the web view. Status says whether any project is billable yet and lists local GitHub clones; apply creates the first customer file and the project that bills to it (backups first). Saving clears the report cache. |
| `/__gittan/reported` | `{"action": "show"}` or `{"action": "show", "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}` (provide both `from` and `to`, or neither) / `{"action": "set", "items": [...], "dryRun"?}` | read/write confirmed hours in `~/.gittan/reported/YYYY-MM.jsonl` by default (or `$GITTAN_HOME/reported/YYYY-MM.jsonl` when `GITTAN_HOME` is set; same store as `gittan reported review`) |
| `/__gittan/nocfo-invoice` | `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "dryRun": true/false, "checkReceiver"?: true, "attachTimesheet"?: true, "projects"?: ["…"], "expectBusinessKey"?: "…"}` | preview or create NoCFO sales-invoice **DRAFT**s from confirmed hours and attach a generated timesheet PDF (never accepts or sends; the preview returns `businessKey`, a 12-char hash of the business; pass it back as `expectBusinessKey` on create and the bridge answers `code: "business_changed"` without sending anything if the business changed since the preview; credentials resolve flags > `gittan serve` environment > Gittan's store `~/.gittan/nocfo.json` (token and business, saved from hive) > local `nocfo auth configure` store `~/.config/nocfo-cli/config.json` (token only) — `NOCFO_API_TOKEN` and `NOCFO_BASE_URL` each fall back independently to `api_token` and optional HTTPS `base_url` in `~/.config/nocfo-cli/config.json` when unset, so a stored `base_url` may still apply when `NOCFO_BASE_URL` is unset even if `NOCFO_API_TOKEN` is set in the environment; the business comes from `NOCFO_BUSINESS` or Gittan's store) |
| `/__gittan/intent` | `{"action": "show", "from"?: "YYYY-MM-DD", "to"?: "YYYY-MM-DD"}` / `{"action": "set", "bindings": [{"session": "...", "project": "..."}]}` | chat sessions with hours but no project (last 7 days when `from` is omitted), and binding one to a configured project. Same append-only `intent-capture.jsonl` as `gittan intent` (`via: "hive"`); every binding is checked before any is written. Saving clears the report cache. |
| `/__gittan/block-edits` | `{"action": "show", "from"?: "YYYY-MM-DD", "to"?: "YYYY-MM-DD"}` / `{"action": "set", "edits": [{"ref": "YYYY-MM-DDTHHMM", "start"?: "HH:MM", "end"?: "HH:MM", "text"?: "..."}]}` | corrected start/end and invoice text for one block, keyed by its observed start (the same ref confirmed hours carry). Append-only `block-edits.jsonl`, latest wins; an item with only `ref` undoes the correction. The evidence is not changed, and hours on an invoice still come from `/__gittan/reported`. The text replaces the project name on NoCFO draft rows. |
| `/__gittan/summarize` | `{"range": "...", "rows": [...], "language": "sv", "purpose"?: "week" \| "invoice"}` | your AI command, see below. `invoice` writes customer-facing invoice text (no amounts, no review notes). A row may carry `evidence: [string]` (the session's commit messages, text you wrote on GitHub, AI chat titles, page titles; max 12 per row and 400 characters each, links stripped) so the AI can say what was done. |
| `/__gittan/invoice-lines` | `{"action": "status"}` / `{"action": "suggest", "rows": [{"id": "...", "day": "YYYY-MM-DD", "project": "...", "title"?: "...", "evidence"?: [string]}], "language"?: "sv" \| "en"}` / `{"action": "save", "lines": [{"refs": ["YYYY-MM-DDTHHMM"], "text": "..."}]}` | invoice text per row from your AI command, see below. All rows must be for one customer. `suggest` saves nothing and returns `null` for a row the AI could not write, or where it stated hours or money. `save` stores the texts you accepted as `block-edits`, keeping corrected times. `status` says which AI is configured and where the prompt goes (`local`, `claude` or `unknown`). |
| `/__gittan/invoiced` | `{"action": "show"}` / `{"action": "record", "customer": "<slug>", "from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "rows": [{"project", "day", "hours", "text"?, "refs"?}], "checked"?: true}` / `{"action": "pdf", "id": "...", "language"?: "sv" \| "en"}` / `{"action": "undo", "id": "..."}` | which hours were invoiced, in `invoice/invoiced.jsonl` (append-only, mode 0600). `record` is a work report for hours invoiced outside Gittan: only approved hours that no invoice holds are taken, and the price comes from the customer file. `code: "maybe_invoiced"` means a NoCFO draft whose rows Gittan does not know may hold them; send `checked: true` once the person has looked. `pdf` answers `filename` and `base64`. NoCFO drafts are recorded by `nocfo-invoice`. Undoing a NoCFO record does not delete the draft in NoCFO. |
| `/__gittan/backup` | `{}` | a zip of `~/.gittan` as `filename`, `files` and `base64`, with restore instructions inside. Keys and sign-ins, the cache, the installed web view, hidden files and links are left out. A file that cannot be read means no copy. |
| `/__gittan/git-install` | `{}` | opens Apple's dialog for the command line tools, which hold git. The person installs or cancels there. `opened: false` on other systems, or when it could not be opened. |

## Read-only status routes (GET)

| Route | Query parameters | Runs |
| --- | --- | --- |
| `/__gittan/nocfo-invoice/status` | optional `from=YYYY-MM-DD&to=YYYY-MM-DD` (together), `ids=101,102` (positive integer invoice IDs, max 50), `offset=0` (non-negative integer), `limit=50` (`1..50`) | strictly read-only live status lookup via `GET /v1/invoicing/{business}/invoice/{id}/` for drafts recorded in the local NoCFO op-log (and/or requested `ids`). Pages up to `limit` drafts per call with `totalMatched`, `offset`, `limit`, `remaining`, `hasMore`, and `nextOffset` metadata (`summary.totalMatched` / `summary.truncated`), runs lookups with bounded concurrency and an overall wall-clock budget, and returns per-draft `state` (`ok`, `deleted` on HTTP 404, or `error`), live `invoiceStatus` (`DRAFT`, `ACCEPTED`, `PAID`, `CREDIT_LOSS`), `invoiceNumber`, `attachmentCount`, `totalAmount`, `updatedAt`, and `checkedAt`. Never mutates invoices or leaks `NOCFO_API_TOKEN` / `NOCFO_BUSINESS`. |
| `/__gittan/doctor` | optional `live=1` | `gittan doctor --json` for the web view's health card: each check as `{name, status: ok\|warn\|fail\|na, detail, fix}` where `fix` is `{key, text}` (a plain next step, e.g. `full_disk_access`) or `null`, plus `counts` and `next_steps`. Offline by default (no GitHub/NoCFO calls); `live=1` adds the live API checks. Read-only. |
| `/__gittan/sync-sources` | none | Read-only discovery of local and external systems available to sync against on this machine (`count` + `sources` list with `id`, `name`, `kind`, `ready`, `detail`). Filesystem and env checks only; no network calls. |

## Week summary with your own AI

Nothing is configured by default. Pick one:

```bash
export GITTAN_SUMMARIZE_CMD="ollama run llama3.2"   # fully local
export GITTAN_SUMMARIZE_CMD="claude -p"             # your own Claude account (leaves the machine)
```

or write `~/.gittan/summarize.json`:

```json
{"command": ["ollama", "run", "llama3.2"]}
```

Restart `gittan serve` after changing it. The bridge sends the prompt (the
week's rows: date, project, hours, tag, title) to the command on stdin and
returns what it prints. The command is read from this machine only; a web page
cannot choose it.

Privacy depends on the command: with Ollama the rows never leave the machine.
With `claude -p` (or any other cloud-backed CLI) the prompt goes to that
service under your own account.

For `claude`, this form is safer than plain `claude -p`: no tools, no hooks or
project files, and no saved session that Gittan would later count as work.

```json
{"command": ["claude", "-p", "--safe-mode", "--tools=", "--no-session-persistence"]}
```

## Invoice lines that follow the customer's style

`/__gittan/invoice-lines` asks the same AI for one short text per project and
day. It is told nothing about hours or prices. Before it writes, it reads two
things about that one customer, never about another:

- `~/.gittan/invoice/customers/<slug>.style.md`, next to the customer's `.yaml`.
  Optional free text: wording rules, words to avoid, lines from old invoices. The
  first 6,000 characters are used. Lines that state hours or money are left out.
- The latest 20 texts you accepted for that customer's confirmed time. A text keeps
  the customer it was written for: move the project to another customer, and its
  old texts are not shown to the AI for the new one. Texts saved before Gittan
  kept the customer, or before the time was confirmed, are not used as examples.

### Serve token

Every route except `health` (and the web view's own files) needs the header
`X-Gittan-Token: <token>`. The token is in `~/.gittan/serve-token` (mode 0600,
made on first start, same across restarts). `gittan serve` opens the web view as
`http://127.0.0.1:<port>/#gittan-token=<token>`; hive keeps it in localStorage.
The browser is launched on `~/.gittan/open-hive.html` (0600), which forwards to
that link, because the launcher's arguments (`open` / `xdg-open`) are readable by
other accounts; the token never appears in a process argument.
For an `--allow-origin` page, serve prints a one-time link with the token.
Without it a route answers 401 `{"code": "token_required"}`; `health` answers
`tokenRequired` / `tokenOk`. This keeps other user accounts on the same machine
out, which Origin and Host checks cannot do. From a script:
`curl -H "X-Gittan-Token: $(cat ~/.gittan/serve-token)" …`.
