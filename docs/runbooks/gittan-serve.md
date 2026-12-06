# `gittan serve`: the local bridge for the Gittan web view

The web view (gittan-hive) can be opened in any browser. It reads and edits
your Gittan data through `gittan serve`, which runs on your own machine and
listens on `127.0.0.1` only. Hours, project rules, customers and keys stay on
the machine.

```bash
gittan serve                                   # http://127.0.0.1:8787
gittan serve --allow-origin https://hive.example.com   # a hosted web view
```

Pages on this machine (`http://localhost:*`, `http://127.0.0.1:*`) may always
call the bridge. A hosted web view must be named with `--allow-origin` (or
`GITTAN_SERVE_ORIGINS=https://a,https://b`); every other page gets 403.

## Routes (POST, JSON body)

| Route | Body | Runs |
| --- | --- | --- |
| `/__gittan/health` | `{}` | version check |
| `/__gittan/billing` | `{}` | customers + project-to-customer map (`billing.json` shape) |
| `/__gittan/report` | `{}` or `{"from":"YYYY-MM-DD","to":"YYYY-MM-DD"}` | `gittan report` as JSON (last 90 days when the dates are omitted). The week view uses this when no export file is present. |
| `/__gittan/projects` | `{"action": "show"}` / `{"action": "set", ...}` | `gittan projects-show` / `projects-set` |
| `/__gittan/customers` | `{"action": "show"}` / `{"action": "set", ...}` | `gittan customers-show` / `customers-set` |
| `/__gittan/reported` | `{"action": "show"}` or `{"action": "show", "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}` (provide both `from` and `to`, or neither) / `{"action": "set", "items": [...], "dryRun"?}` | read/write confirmed hours in `~/.gittan/reported/YYYY-MM.jsonl` by default (or `$GITTAN_HOME/reported/YYYY-MM.jsonl` when `GITTAN_HOME` is set; same store as `gittan reported review`) |
| `/__gittan/nocfo-invoice` | `{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "dryRun": true/false, "checkReceiver"?: true, "attachTimesheet"?: true}` | preview or create NoCFO sales-invoice **DRAFT**s from confirmed hours and attach a generated timesheet PDF (never accepts or sends; credentials come only from the `gittan serve` environment and local `nocfo auth configure` store `~/.config/nocfo-cli/config.json` — `NOCFO_API_TOKEN` and `NOCFO_BASE_URL` each fall back independently to `api_token` and optional HTTPS `base_url` in `~/.config/nocfo-cli/config.json` when unset, so a stored `base_url` may still apply when `NOCFO_BASE_URL` is unset even if `NOCFO_API_TOKEN` is set in the environment, while `NOCFO_BUSINESS` remains required) |
| `/__gittan/summarize` | `{"range": "...", "rows": [...], "language": "sv"}` | your AI command, see below |

## Read-only status routes (GET)

| Route | Query parameters | Runs |
| --- | --- | --- |
| `/__gittan/nocfo-invoice/status` | optional `from=YYYY-MM-DD&to=YYYY-MM-DD` (together), `ids=101,102` (positive integer invoice IDs, max 50), `offset=0` (non-negative integer), `limit=50` (`1..50`) | strictly read-only live status lookup via `GET /v1/invoicing/{business}/invoice/{id}/` for drafts recorded in the local NoCFO op-log (and/or requested `ids`). Pages up to `limit` drafts per call with `totalMatched`, `offset`, `limit`, `remaining`, `hasMore`, and `nextOffset` metadata (`summary.totalMatched` / `summary.truncated`), runs lookups with bounded concurrency and an overall wall-clock budget, and returns per-draft `state` (`ok`, `deleted` on HTTP 404, or `error`), live `invoiceStatus` (`DRAFT`, `ACCEPTED`, `PAID`, `CREDIT_LOSS`), `invoiceNumber`, `attachmentCount`, `totalAmount`, `updatedAt`, and `checkedAt`. Never mutates invoices or leaks `NOCFO_API_TOKEN` / `NOCFO_BUSINESS`. |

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
