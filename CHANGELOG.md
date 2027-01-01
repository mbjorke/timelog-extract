# Changelog

## Unreleased

- Upgrading: Gittan now keeps its own log of observed work on your computer without
  being asked (`~/.gittan/evidence`), because apps delete their history after about a
  month and hours went with it. It holds what reports already show, including page
  titles and mail subjects or recipients. If you sync `~/.gittan` with git, the log goes
  along. Turn it off with `"shadow_log": "off"` in `timelog_projects.json`, and delete it
  with `gittan evidence --erase`. That does not reach copies already in git history or
  on a remote; those you remove there.
- Change: `gittan doctor` no longer warns when that log is off.

- Feat: the Claude plugin asks which project a chat is for when it starts in Claude Code
  and the folder, repository and branch do not say. Once per chat, and the answer counts
  for that chat only. Turn it off with `"ask_about_chats": "off"` in
  `timelog_projects.json`.
- Change: one Claude plugin instead of two. `claude-plugin-directory/` is gone, and the
  plugin's texts no longer ask you to run `gittan mcp-setup`, which still exists.

## 0.10.0 - 2026-12-30

- Upgrading: `gittan serve` fetches web view 0.5.0 by itself when an older one is
  installed. Hours you have approved do not change, but older weeks can show other
  hours than before: more from Cursor's older chats, fewer where an open Cursor window
  counted as work. Look at the days before you invoice an old month again.
- Feat: `claude-plugin-directory/`, the plugin for Claude with instructions only, made
  for Claude's plugin directory. You connect Gittan yourself with `gittan mcp-setup`.
- Feat: `--activitywatch-source on` reads ActivityWatch on your computer and lists
  the time no session covers, with app and window title, for work in apps that leave
  no log. Off by default, and it never changes hours or what is billable.
  `gittan doctor` warns when ActivityWatch has stopped recording. See
  `docs/sources/activitywatch-integration.md`.
- Change: files that Gittan can build again, such as the last report for `gittan serve`,
  are kept in the computer's cache folder (`~/Library/Caches/gittan` on a Mac) and no
  longer in `~/.gittan`, which holds only what must not be lost. Existing files move by
  themselves. With `$GITTAN_HOME` set they stay in that folder.
- Faster: `gittan serve` keeps what it read from finished days in a small database in the
  cache folder, and reads only the last days again. A day is read anew at least once a
  week, and when project rules change. In the terminal: `gittan report --stored-days on`.
- Feat: chats in Cursor and Grok Build on this computer count prompt by prompt, for
  months back. Before, only Cursor's own logs were read, and those are gone within
  days. The text of a prompt is never used.
- Fix: Cursor moved its list of chats, so their names, branches and older chats were
  missing. Gittan reads the new place, and counts chats from before the transcripts had
  times by when you sent each message. Messages Cursor wrote itself are left out.
- Feat: new source `Grok Bot` counts your messages to your bots. The app keeps only
  the newest 200 per bot, so each report saves their times (never what they say) in
  `~/.gittan/grok-bot/history.json`. A bot often helps with several customers, so a
  day without a link to a repository waits for you to sort it.
- Fix: `gittan intent` keeps your choices where reports read them, also when
  `GITTAN_HOME` points somewhere else.
- Fix: chats without a project, in Grok Bot or the Cursor and Grok Build agent,
  neither take time from a customer nor add to it. Away from other work they make
  sessions of their own, which wait for you to sort them.
- Fix: an open Cursor window gave a few minutes of work about every 50 minutes, day and
  night, when the app restarted its own parts. Those log lines no longer count, also in
  weeks that are already saved. The same goes for VS Code, Devin and Antigravity.
- Fix: reports made in winter showed summer work an hour early, and work just after
  midnight on the day before. Each day now has the clock it had then. Lines from
  `TIMELOG.md` land beside the work they describe, so some older months get fewer hours.
- Feat: `/__gittan/backup` makes one zip of your Gittan data, without keys, so you can
  keep a copy without git.
- Feat: `gittan doctor` says so when you have code projects but no git, and the web
  view can open Apple's install dialog for it. Without code projects it stays quiet.
- Fix: on a Mac without Apple's developer tools, Gittan no longer runs the `git`
  placeholder that opens the install dialog. Git commits are then simply not read.
- Feat: Microsoft Teams is a source (`--teams-source auto|on|off`). Gittan reads
  local classic and new-Teams History titles and timestamps, and optional Graph
  chat topics and meeting subjects when `TEAMS_ACCESS_TOKEN` is set. Message
  bodies are never collected. `gittan doctor` reports install, History, and
  token state. New Teams on a Mac is read only with `--teams-source on`: macOS then
  asks for access to its data, and the report waits for the answer. See
  `docs/runbooks/teams-source.md`.
- Feat: Safari history is a source (`safari` / `Safari`). Gittan reads
  `~/Library/Safari/History.db` on macOS as passive browser context, the same
  class as Chrome. `--safari-source auto/on/off` (default `auto`) and
  `gittan doctor` report a missing database or Full Disk Access.
- Feat: your own commits in the git repositories on this computer count as work, so a
  new user's first week is not empty. No setup: Gittan looks in the usual code folders
  and only counts commits by the repository's own `user.email`. A commit gives a few
  minutes, not the hours behind it. An existing `timelog_projects.json` keeps this off
  until you add `"git_commits": "on"`, so old weeks do not change.
- Feat: Chrome history is read on Linux too, also from Flatpak, and from Chromium
  (package or Snap). Before, Gittan only looked where Chrome keeps it on a Mac.
- Fix: `gittan doctor` no longer talks about Full Disk Access outside a Mac, and does
  not warn there about Screen Time, which only exists on a Mac.
- Fix: the installer shows a plain path (`~/.local/bin/gittan`, not
  `~/.local/share/../bin/gittan`) and no longer says that it takes a minute.
- Fix: `gittan report --git` missed commits from the first and last day of a period,
  depending on the time of day it was run.
- Fix: `gittan doctor` shows when Teams last logged something, and is no longer green when
  that was more than a month ago. The hint about Full Disk Access names Safari, and says
  that the app that runs Gittan needs it, which can be the Claude app.
- Feat: Slack is a report source (`slack` / `Slack`). With a read-only user
  token (`SLACK_USER_TOKEN`, `SLACK_API_TOKEN`, or hive), Gittan counts messages
  you sent as communication context. Events keep timestamps and
  workspace/channel labels only; message text is never stored. `--slack-source`
  is auto/on/off, and `gittan doctor` reports token presence without printing
  the token. See `docs/runbooks/slack-source.md`. The web view can ask Slack whether
  the saved key works and may search.

## 0.9.0 - 2026-12-26

- Feat: Figma is a source. Gittan reads Figma Desktop `settings.json` for file
  titles and timestamps, and optional `FIGMA_TOKEN` for version history. Design
  document contents, comments, and desktop login tokens are never read. See
  `docs/sources/figma.md`.
- Feat: Gittan remembers which hours were invoiced, with text, price and where they
  went, in `~/.gittan/invoice/invoiced.jsonl` (only on your computer). Those hours
  are left out of the next NoCFO draft and of `gittan_invoice_basis`.
- Fix: a NoCFO draft for one week and then one for the whole month no longer puts
  that week on two invoices.
- Feat: `/__gittan/invoiced` makes a work report as PDF for hours you invoice in
  another system, and takes it back if you change your mind.
- Fix: hours approved before a project was renamed count again. When the earlier name
  is among the project's `aliases`, they are in the invoice basis and drafts under the
  name it has now, and Gittan no longer asks about those days a second time.
- Upgrading: `gittan serve` fetches web view 0.4.0 by itself when an older one is
  installed.
- Feat: `gittan lovable connect` signs in to your own Lovable account in the
  browser (read-only, on any Lovable plan) and counts the work in your Lovable
  projects, also what you did on the phone or another computer. Each prompt you
  sent becomes an event named after the project and what Lovable changed. Prompt
  text is never stored. Projects someone else owns count only after
  `gittan lovable include`, because Lovable does not say who wrote a prompt.
  `/__gittan/lovable-account` does the same from the web view.
- Feat: `Lovable (desktop)` rows show the project's name instead of its id once
  the account is connected.
- Feat: `gittan cloud-agents connect` counts your Cursor and Grok Build cloud
  agents, which leave no trace on your computer. One API key covers both. Each
  prompt you sent becomes an event with the agent's name and repository; the time
  the agent then worked alone is not counted, and prompts and answers are never
  stored. Agents a program started, such as reviewers of every pull request, are
  kept apart from your hours and listed per project in the web view. See
  `docs/runbooks/cloud-agents.md`.
- Fix: comparing with Toggl for a period more than three months back no longer
  says that Toggl is not answering. Toggl refuses such days, and
  `/__gittan/toggl-entries` now says so with `too_old` and the first day it has.
- Feat: the Claude plugin writes the email that tells a customer what the hours went
  to, and a list per day. Your rules for each customer stay on your computer, in
  `~/.gittan/invoice/customers/<name>.report.md`, and are read only when a text or
  a draft is to be written (`include_writing` in `gittan_invoice_basis`).
- Fix: a long report for a busy GitHub account no longer loses all of its GitHub
  activity. GitHub only gives the newest 300 events; Gittan now keeps those and
  says from which day they begin.
- Fix: when the AI command for summaries and invoice texts fails, the web view shows
  the command's own message, such as an expired Claude sign-in, instead of "no output".
- Perf: reports are much faster on a Mac with a large Lovable desktop cache. Gittan
  remembers the project names in `~/.gittan/cache/lovable-titles.json` (only on your
  computer) and reads only cache files that are new since the last report.
- Feat: the JSON report carries the first 300 characters of each Claude Code comment
  in `excerpt`, so an invoice text can say what was built. Keys and passwords are
  masked, and the excerpt is kept out of the evidence store and the saved report.
- Fix: new files in `~/.gittan/cache` stay out of git when that folder is a repository.

## 0.8.0 - 2026-12-25

- Upgrading: `gittan serve` fetches web view 0.3.0 by itself when an older one is
  installed.
- Install: the one-line installer no longer stops when Python is missing or too
  old, as on a new Mac. It then uses uv, which brings its own Python, and ends
  by saying how to start Gittan.
- Feat: `/__gittan/toggl-entries` reads the person's own Toggl entries
  (read-only), so the web view can show only the work that is missing in Toggl.
  Descriptions stay out of the answer, and answers are kept for ten minutes
  because Toggl allows 30 such requests an hour.
- Fix: `gittan serve` no longer looks up the machine's name when it starts,
  which on a Mac could take half a minute and raise a local network question.
- Feat: `gittan mcp` lets Claude Desktop, Claude Code, Cursor and other MCP apps
  ask about your hours, save your answer about days waiting for approval, sort
  chats without a project and collect a customer's invoice basis. It runs on your
  computer, holds no accounting keys, and saves nothing without your own answer,
  which is stored with the record. Connect an app with `gittan mcp-setup`. See
  `docs/runbooks/gittan-mcp.md`.
- Feat: a plugin for Claude in `claude-plugin/`. It connects `gittan mcp` in Claude
  Code and Cowork, and teaches Claude the way from "what should I invoice?" to
  approved hours and an invoice basis. The status line plugin in
  `claude-code-plugin/` is now called `gittan-statusline`, so both can be installed.
- Fix: a web address that every customer's work passes through, such as
  `supabase.com/dashboard`, `docs.google.com/document` or `claude.ai/design`, no
  longer beats a customer's own name in the page title. It counts only when nothing
  else fits. **This can move hours between projects** that have such a rule;
  `gittan doctor` now lists them.
- Feat: `gittan mcp` can say why hours landed on a project, point out risky rules,
  show which hours a change would move, and save it after your answer, with a
  backup and a way to undo it.
- Feat: `gittan mcp` can add work Gittan cannot see, such as a meeting or a call
  (`gittan_add_time`). It needs the day, the hours and what was done, counts as
  approved, and can be changed or removed the same way.
- Feat: `/__gittan/toggl-add` puts the hours missing in Toggl into Toggl at the
  time they happened, and takes them out again. Toggl is read right before
  writing, so an hour that is already there is never added twice.
  `/__gittan/toggl-projects` lists the projects to choose from; the choice is
  saved as `toggl_project_id`. `gittan toggl-sync` skips a project and day that
  already has hours added this way.
- Fix: reports no longer shrink as other apps delete their history. When
  `"shadow_log": "on"` keeps Gittan's own copy, `gittan report`, the web view and
  `gittan mcp` now count it (`--shadow-replay auto`, the new default). **Older
  periods can show more hours than before**, and a day you approved can ask again.
  Commits by cloud agents stay out; `--shadow-replay on` still adds them. Without
  the log, `gittan mcp` warns that hours older than a month may be too low.
- Fix: `gittan mcp` asks about AI chats without a project before hours are
  approved. Their time is in nobody's hours, so it was easy to bill too little.

## 0.7.0 - 2026-12-24

- Security: every data route on `gittan serve` needs a per-machine token
  (`~/.gittan/serve-token`, mode 0600). `gittan serve` opens the web view with
  it, so there is nothing to type. The web view must be 0.2.0 or newer.
- Feat: `gittan serve` replaces a downloaded web view that is too old for this
  Gittan by itself, so upgrading only Gittan does not leave a page without hours.
  With `GITTAN_HIVE_DOWNLOAD=0` it keeps the old one and says so: run
  `gittan hive-install`, then restart. If you pinned a source that is too old
  itself (`GITTAN_HIVE_MANIFEST`, or `hive_manifest` in `~/.gittan/serve.json`),
  update or remove the pin first, or the same old version is installed again.
- Feat: with a gittan-hive clone, `gittan serve` rebuilds the web view when the
  clone has moved on.
- Feat: `gittan doctor` warns when Claude Code deletes chats before Gittan has
  read them (30 days by default, while Gittan reads 90) and says which setting
  keeps them longer. Gittan never changes that setting.
- Feat: `/__gittan/nocfo-invoice` takes `projects`, so one customer's page in
  hive previews and creates only that customer's draft. Drafts stay whole per
  contact and period. Each draft also carries `contactName`.
- Feat: `/__gittan/nocfo-options` lists NoCFO contacts and products (read-only)
  so a customer can be linked by name instead of by typing ids.
- Perf: confirming hours in the web view no longer drops the cached report, so
  the next page load shows the hours at once instead of rebuilding them.
- Feat: several GitHub accounts, each with its own token
  (`/__gittan/github-accounts`, `~/.gittan/github.json`). With its own token an
  account's private repos count too; before, only public activity was read, also
  with `GITHUB_TOKEN` set. One account that fails no longer hides the others.
- Feat: `/__gittan/connection-check` asks NoCFO, Jira, Toggl or GitHub whether
  the saved key works.
- Feat: the GitHub source keeps what you wrote: pull request titles and
  descriptions, comments and reviews. GitHub stopped sending the titles in October
  2025, so they are read from each repository's pull request list. The text is in
  an event's own `text` field in the JSON report and is not saved in the evidence
  store. Invoice text suggestions can use up to 400 characters per evidence line.
  A GitHub token needs read access to Events and Pull requests.
- Fix: GitHub pushes no longer say "0 commits"; GitHub stopped sending the count.
- Feat: `collector_status` in the JSON report carries `seconds` per source.
- Feat: `/__gittan/invoice-lines` on `gittan serve` suggests one invoice text per
  project and day with your own AI (`summarize.json`). It follows the customer's
  optional `invoice/customers/<slug>.style.md` and the texts you accepted before
  for that customer. The AI never sees hours or prices, and nothing is saved
  until you accept a text.
- Feat: `/__gittan/block-edits` on `gittan serve` saves a corrected start and end
  time and an invoice text for one block of time (`~/.gittan/block-edits.jsonl`,
  append-only). The text is used on `gittan nocfo-invoice` draft rows instead of
  the project name.
- Feat: time spent in Claude project threads and the project chat reaches the
  report through the `Claude Code (cloud)` source. The scheduled sync saves the
  project's chat and thread pages and runs
  `scripts/cloud_sessions_append.py --from-project`, which keeps one line per
  message the operator wrote (server time, thread title, message id, repo from
  the thread's PR links, and the device from the session's own wake notes via
  `--platforms-from`) and never the message text. Cloud events now carry a
  `session` anchor, so `gittan intent` can rebind them. `--from-events` no
  longer counts the project harness's own seed messages as typed turns.
- Feat: Claude Code sessions started on the phone or the web reach the report as
  the `Claude Code (cloud)` source.
- Feat: NoCFO, Jira and Toggl keys can be saved from the web view into
  `~/.gittan` (mode 0600). Saved secrets are never sent back to the page.
- Feat: pick which calendars count from the web view (`/__gittan/calendars`).
- Feat: onboarding finds repos in `~/src`, `~/Sites` and other common folders,
  and wherever your AI sessions worked.
- Feat: sessions without a project show their repo and first prompt, and websites
  are offered for review even without Screen Time.
- Feat: AI invoice texts can build on commit messages and chat titles.
- Fix: `gittan doctor` has fewer false alarms: a running Chrome is no longer
  "locked", and quiet worklogs, retired device names and an unused second
  `gittan` on PATH are not warnings.

## 0.6.0 - 2026-12-09

- Feat: `gittan serve` installs the Gittan web view by itself for people
  without a gittan-hive clone: it downloads the prebuilt release
  (`gittan-hive.json` manifest + `.tar.gz`), checks size and sha256, unpacks
  plain files only and swaps it into `~/.gittan/hive`. A local clone is still
  built first when there is one. `gittan hive-install [--version X]
  [--manifest URL|FILE]` updates or pins it; `GITTAN_HIVE_DOWNLOAD=0` turns the
  automatic download off. The web view stays a separate program, not part of
  this package. `gittan serve` now opens the browser when run in a terminal
  (`--no-open` to skip).
- Packaging: Homebrew formula `packaging/homebrew/gittan.rb`, checked on macOS
  in CI, and `scripts/homebrew_formula.py` to point it at a PyPI release.

- Feat: events in a time-report calendar (`--calendar-names "Tid:primary_claim"`)
  now count their full duration as hours: a 09:00–11:00 block is 2.0 h. Work
  seen inside the block is merged into the same session, not added on top.
  Meetings calendars (`scheduled_context`) still never become hours on their own.
- Feat: `gittan onboard` (and `/__gittan/onboard` on `gittan serve`) sets up the
  first customer and project without prompts, so a new user can start from the
  web view instead of `gittan setup`. Without `--customer` it reports what is set
  up and which local GitHub clones could become a project. Backups before each save.
- Feat: `gittan doctor --json` prints the health checks as one JSON object
  (`{name, status, detail, fix}` per check, `counts`, `next_steps`) with a
  plain fix for what a person can fix themselves (e.g. Full Disk Access for
  Chrome). `GET /__gittan/doctor` on `gittan serve` returns it for the web
  view's health card; offline by default, `?live=1` adds the API checks.
- Feat: `/__gittan/report` on `gittan serve` returns `gittan report` as JSON
  (last 90 days, or `from`/`to`) so the web view can show hours without a
  separate export file. Same loopback guards as the other routes.
- Feat: `gittan serve` runs a local bridge for the Gittan web view on
  127.0.0.1 only (default port 8787). It answers the same `/__gittan/projects`
  and `/__gittan/customers` requests as the web view's dev server, plus
  `/__gittan/health` and `/__gittan/billing` (the `billing.json` shape), by
  running the prompt-free `gittan` commands. Guards: loopback peer, loopback
  `Host` (DNS rebinding), browser `Origin` must be a page on this machine or one
  passed with `--allow-origin` / `GITTAN_SERVE_ORIGINS`, POST + JSON only,
  argv without a shell. Data never leaves the machine.
- Feat: `/__gittan/summarize` on `gittan serve` writes a week summary with the
  person's own AI command, configured locally only (`GITTAN_SUMMARIZE_CMD`, e.g.
  `ollama run llama3.2` or `claude -p`, or `~/.gittan/summarize.json`). The
  prompt goes to the command on stdin; Gittan sends it nowhere else, but a
  cloud-backed command (`claude -p`) sends it to that service. See
  `docs/runbooks/gittan-serve.md`.
- Feat: `gittan customers-show --json` and `gittan customers-set SLUG` read and edit
  the customer files in `<gittan home>/invoice/customers/` without prompts (`--name`,
  `--hourly-rate` or `none`, `--billing-model`, `--add-key`/`--remove-key`, `--create`).
  Edits touch only those top-level keys line by line, so comments and other keys
  stay; a shape the editor does not understand is refused, not guessed. A backup goes
  to `customers/.backup/` before each save. For the Gittan web view's customer dialog.
- Feat: `gittan nocfo-invoice` reads the NoCFO receiver before asking and lists
  every missing invoicing field at once (street, city, postal code, and a
  business id when the contact is a company). A 412 prints those field names
  instead of the raw response. `--dry-run` stays offline and says the receiver
  is not checked.
- Feat: `gittan reported confirm --item PROJECT@YYYY-MM-DD[=HOURS]` confirms observed
  project-days without prompts, so an app (the Gittan web Tid view) can turn its
  approvals into reported time that `gittan nocfo-invoice` then invoices. Differing
  hours are stored as *edited*; a project-day Gittan never observed is refused
  (exit 2), never invented.
- Feat: `gittan projects-show --json` and `gittan projects-set PROJECT` read and edit
  one project's rules without prompts (customer, `--add-term`/`--remove-term`,
  `--nocfo-contact-id`/`--nocfo-product-id`, `none` clears). Only the named fields
  change, other keys stay as they were, a backup is written before each save, and
  `--dry-run` writes nothing. For apps such as the Gittan web view's edit dialog.
- Feat (GH-470): cloud sessions capture themselves. A Claude Code Stop/SessionEnd
  hook (`scripts/hooks/claude_cloud_capture.sh`) runs `gittan capture` in a cloud
  container and pushes the evidence to the private data repo before the container
  is reclaimed. Opt-in (cloud session + `GITTAN_HOME` data repo + `shadow_log`), one
  device label per session, and it never fails the session.
- Feat: `gittan nocfo-invoice` creates NoCFO sales-invoice **drafts** from approved
  (confirmed/edited) reported time. Hours go in `product_count`; name, unit, price
  and VAT come from the NoCFO product. Dry-run is offline; a real run shows the
  exact payload and each draft needs an interactive yes; Gittan never accepts or sends an invoice. Map projects
  with `nocfo_contact_id` + `nocfo_product_id`; token from `NOCFO_API_TOKEN`.

## 0.5.0 - 2026-08-23

Attribution stops requiring configuration, and the payload starts carrying the
evidence behind a number rather than only the number.

### Attribution without configuration

- Feat (GH-527): work in a repository no profile claims is attributed to its git
  remote (`owner/repo`) instead of landing as `Uncategorized`. Derived and
  in-memory only — `timelog_projects.json` gains no new writer. A declared
  profile always wins, and a derived slug that collides with a declared name is
  refused rather than merged, in either direction. Derived rows are marked as
  such and carry no billable total, on the group row as well as the detail row.
- Fix: identity now requires a **published host**. A local path, a relative
  remote (`work/clone`), every spelling of the `file:` scheme, and scp-style
  remotes for hosts other than github.com previously produced fabricated slugs
  such as `work/acme-client` — a directory name, sometimes a customer's, as a
  visible project row.

### The payload carries its evidence

- Feat: each event carries its `anchors` (repo slug, directory leaf, branch,
  session title). Consumers could show *that* an hour belonged to a project and
  never *why*. Absent, never empty, when an event anchors to nothing.
- Feat: each session carries `project_hours`, the split the report itself
  credited, so a consumer no longer has to guess how a mixed session divides.
- Payload version is now `4`. Both additions are optional and `projects` keeps
  its shape, so existing readers of per-project hours need no change.

### Evidence that was being kept but not shown

- Feat: shadow-log replay now covers today, not only closed windows. Live
  sources are authoritative for today only where a live source exists — a commit
  made by a cloud agent or another device has none on this machine, so its
  evidence was withheld for a day or lost. Double counting is prevented by
  fingerprint, not by the calendar.
- Fix: the global post-commit hook no longer records commits made in temporary
  directories. Test-suite fixtures were being written into the real ledger as
  evidence. `GITTAN_HOOK_ALLOW_TEMP=1` overrides.

### Failures that reported success by saying nothing

- Fix: the autocommit timer's push and capture steps no longer fail silently.
  `git push -q 2>/dev/null || true` reported success by printing nothing, so a
  diverged history could fail on every run indefinitely with no trace. The
  failure is now logged; it still never blocks the commit.
- Fix: `setup-global-timelog` shows readable paths. In a narrow terminal every
  value rendered `/Users/…`, so the table could not answer the question it was
  asking before requesting permission to change those paths.




### Sources

- Fix (GH-448): Lovable Desktop no longer treats idle open-app Chromium
  cache/network mtimes as authorship-looking rows — ambient host heat stays
  presence-only without a map-UUID nudge, while project-page / chat / edit /
  `tiba=` (or config-mapped) cache traffic keeps titles. Storage fallback
  already scans WAL `.log` only and skips sticky `editor-store` UUIDs (related
  presence≠authorship: #327).

### Accuracy

- Fix: Claude.ai / Gemini (web) tracked-URL collectors emit a bounded per-window
  heartbeat (reusing `chrome_collapse_minutes`, UTC day reset) instead of one
  first-visit per calendar day, so sustained same-URL work keeps session span
  without reopening the passive-web noise floodgate
  ([#414](https://github.com/mbjorke/timelog-extract/issues/414)).

## 0.4.2 - 2026-08-10

### Accuracy

- Collectors: a `/Users/...` path scraped out of an IDE log line is **no longer
  assumed to be a workspace**. Cursor and the VS Code forks now accept one only
  when a workspace you actually opened vouches for it, and a nested file
  attributes to that workspace's root rather than to whatever directory it sits
  in. Previously any path a log line happened to mention became a project, so a
  directory an agent wrote session data into could outrank every real repository
  ([#530](https://github.com/mbjorke/timelog-extract/pull/530)).

### Reports

- New **Lifetime max** column: hours per project across the window the observed
  cache retains, summed from data already on disk — no collector runs. Projects
  with no activity in the selected period still get a row, so a project you
  worked on last month is not invisible today
  ([GH-537](https://github.com/mbjorke/timelog-extract/issues/537)).
- The column is labelled a **ceiling, not a measurement**, and says so in a
  footnote. The cache is keep-max: a run can raise a day's value and never lower
  it, so the figure is the most any run ever detected. `Hours` re-scans the
  sources and can legitimately differ for the same day
  ([GH-543](https://github.com/mbjorke/timelog-extract/issues/543)).

### Setup and mapping

- The project-mapping step in `gittan setup` is an offer, not a requirement. Its
  prompt defaults to **No**, says the step is optional, and names `gittan map`
  as the way to do it later. Declining completes normally and the closing
  next-steps no longer send you back to re-run setup
  ([GH-526](https://github.com/mbjorke/timelog-extract/issues/526)).
- Cancelling a mapping prompt now **stops the queue instead of discarding what
  you already answered**. Ctrl-C behaves the same
  ([GH-522](https://github.com/mbjorke/timelog-extract/issues/522)).

### Data safety

- The global commit hook **skips Gittan's own data directory**. Following the
  autocommit runbook made that directory a git repo, so every auto-commit fired
  the hook, which wrote an event and a worklog inside it, which the next tick
  committed — a loop that never settled and fabricated attributed activity each
  time ([GH-535](https://github.com/mbjorke/timelog-extract/issues/535)).
  **After upgrading, run `gittan setup`**: the on-disk hook is only refreshed
  there, so an installed copy stays on the previous version until you do.

### Tooling

- `gittan -v` works as well as `gittan -V`
  ([GH-525](https://github.com/mbjorke/timelog-extract/issues/525)).
- New `scripts/reconcile_snapshot.py`: compares a captured truth payload, the
  observed cache, and a fresh rescan for one period, and names the failure mode —
  evidence decay, re-attribution, upward drift — so the two are not conflated.
  Read-only ([#547](https://github.com/mbjorke/timelog-extract/pull/547)).
- The kanin loop picks its reviewer: Greptile when its CLI is signed in, else
  CodeRabbit, overridable with `RABBIT_LOOP_REVIEWER`
  ([#539](https://github.com/mbjorke/timelog-extract/pull/539)).

### Privacy

- Real client, engagement and personal identifiers removed from test fixtures,
  documentation and example config. Tests ship in the sdist, so these were
  published as well as committed
  ([GH-431](https://github.com/mbjorke/timelog-extract/issues/431)).

## 0.4.1 - 2026-08-07

- Install: `https://gittan.sh/install` **cleans PATH shadows by default** (Anaconda /
  old `pip --user` that would keep `gittan -V` on an old version). Opt out with
  `--no-fix-shadow`. `gittan doctor` warns on the same conflict. Prefer the
  installer or pipx on Python 3.10+ — bare `pip install -U` on 3.9 silently stays
  on 0.3.0 ([#518](https://github.com/mbjorke/timelog-extract/pull/518)).

## 0.4.0 - 2026-08-07

- Sources: **Devin Desktop** (Cognition; formerly Windsurf) — scan the macOS
  Application Support `Devin` directory plus legacy `Windsurf` /
  `Windsurf - Next` dirs; report/doctor source label is `Devin Desktop`
  ([#423](https://github.com/mbjorke/timelog-extract/pull/423),
  [#426](https://github.com/mbjorke/timelog-extract/pull/426)).
- Sources: **VS Code** (stock `Code` / `Code - Insiders`) via shared fork log
  scrape plus workspace ``chatSessions`` (Copilot / VS Code chat requests) —
  stock logs alone are too thin to match Cursor-class evidence
  ([#422](https://github.com/mbjorke/timelog-extract/pull/422)).
- Capture / multi-device: **`gittan capture`** records this device's AI session
  evidence under `~/.gittan`; reports can show multi-device labels; evidence
  files are keyed per device so a shared data repo has nothing to merge
  ([#469](https://github.com/mbjorke/timelog-extract/pull/469),
  [#477](https://github.com/mbjorke/timelog-extract/pull/477)).
- Intent: **`gittan intent`** binds a chat session to a project by decision
  (not pattern matching); unknown projects and empty configs are refused
  ([#469](https://github.com/mbjorke/timelog-extract/pull/469)).
- Evidence: opt-in **shadow log** for commit events (replaces markdown-only
  capture for that path) ([#440](https://github.com/mbjorke/timelog-extract/pull/440)).
- Review / onboarding (GH-419): create a project from decidable URL candidates;
  new remotes get **Add / Map / Skip** in `gittan review`; candidate provenance
  and decidability polish; park only measured-zero candidates
  ([#450](https://github.com/mbjorke/timelog-extract/pull/450),
  [#452](https://github.com/mbjorke/timelog-extract/pull/452),
  [#468](https://github.com/mbjorke/timelog-extract/pull/468),
  [#488](https://github.com/mbjorke/timelog-extract/pull/488)).
- Cursor (agent): when Multitask/Glass chats are missing from
  `composer.composerHeaders`, enrich labels from Glass PR tabs and/or the git
  branch under `workspace_roots` so detail can show `(@branch)` again
  ([#348](https://github.com/mbjorke/timelog-extract/issues/348)).
- Fix ([#351](https://github.com/mbjorke/timelog-extract/issues/351)): reject
  Glass-derived session titles shaped like `PR #<n>` / `PR #<n>: …`, and skip
  the same shape in GitHub/worklog session-label enrich so sticky PR tabs do
  not overpaint the timeline.
- Fix: stop `Application→dir=application` noise and VS Code AgentsHandoff flood
  ([#447](https://github.com/mbjorke/timelog-extract/pull/447)); drop implausible
  Lovable UUID review candidates
  ([#449](https://github.com/mbjorke/timelog-extract/pull/449),
  [#461](https://github.com/mbjorke/timelog-extract/pull/461)).
- Fix: global git-commit hook no longer fails on import via spooling
  ([#497](https://github.com/mbjorke/timelog-extract/pull/497)); session/capture
  times render on the reader's clock, not UTC
  ([#469](https://github.com/mbjorke/timelog-extract/pull/469)).
- Security: HTTPS-only openers and reject insecure / cross-origin redirects for
  GitHub, Toggl, Briox, and Jira paths
  ([#435](https://github.com/mbjorke/timelog-extract/pull/435),
  [#460](https://github.com/mbjorke/timelog-extract/pull/460),
  [#496](https://github.com/mbjorke/timelog-extract/pull/496),
  [#507](https://github.com/mbjorke/timelog-extract/pull/507)).
- CLI UX: Questionary select + escape hatches, search hero / empty-state
  guidance, projects-audit / calendar-suggest / intent / evidence styling aligned
  with the terminal style guide
  ([#434](https://github.com/mbjorke/timelog-extract/pull/434),
  [#459](https://github.com/mbjorke/timelog-extract/pull/459),
  [#480](https://github.com/mbjorke/timelog-extract/pull/480),
  [#495](https://github.com/mbjorke/timelog-extract/pull/495),
  [#499](https://github.com/mbjorke/timelog-extract/pull/499),
  [#510](https://github.com/mbjorke/timelog-extract/pull/510)).
- Perf: faster Cursor day parsing, timelog `fromisoformat`, group_by_day,
  session presence loops, and lazy HTTPS openers at CLI startup
  ([#432](https://github.com/mbjorke/timelog-extract/pull/432),
  [#456](https://github.com/mbjorke/timelog-extract/pull/456),
  [#465](https://github.com/mbjorke/timelog-extract/pull/465),
  [#498](https://github.com/mbjorke/timelog-extract/pull/498),
  [#501](https://github.com/mbjorke/timelog-extract/pull/501)).
- Packaging: SPDX license metadata
  ([#427](https://github.com/mbjorke/timelog-extract/pull/427)).
- Dev / safety: author-gate and external-PR triage workflows; repo-native
  `/gittan-review`; retire Jules personas (`--agent-gate`); privacy pre-commit
  guard for client data in docs
  ([#428](https://github.com/mbjorke/timelog-extract/pull/428),
  [#430](https://github.com/mbjorke/timelog-extract/pull/430),
  [#441](https://github.com/mbjorke/timelog-extract/pull/441),
  [#455](https://github.com/mbjorke/timelog-extract/pull/455),
  [#512](https://github.com/mbjorke/timelog-extract/pull/512)).

## 0.3.1 - 2026-07-04

- Packaging (#291): **Python floor raised to 3.10** (`requires-python >=3.10`). Released 0.3.0 crashed at CLI startup on Python 3.9 — PEP 604 unions (`str | None`) in Typer command signatures are evaluated at runtime, which 3.9 cannot do; the declared 3.9 support was already broken in practice (3.9 is EOL). Installer now requires 3.10+; CI's python job runs on the floor version (3.10) with a CLI smoke so the floor stays enforced.

## 0.3.0 - 2026-07-02

- UX: Claude Code CLI turns from Desktop inherit session titles via `cliSessionId` (label on each row; no orphan `Claude Desktop` title line).
- UX: session titles keep original app casing, render in orange (not bold), and drop redundant title/project echoes in Cursor/Claude detail tails.
- UX: GitHub timeline rows show `GitHub (login)`; worklog commit rows inherit the nearest prior AI session title (`Worklog` source label, comma-separated detail).
- UX: GitHub delivery rows also inherit the nearest prior AI session title (same 2h/project window as worklog commits).
- UX: Chrome splits GitHub tab titles on `·` into orange page label and repo tail (`Pull requests: mbjorke/timelog-extract`); Cursor branch suffix uses `(@branch)` instead of ` · @branch`.
- UX: Apple Mail and Calendar use the same label/detail split (subject or meeting title in orange; recipient or `[calendar] duration` as muted detail).
- Fix: Apple Mail reads all Sent messages by default (profile `email` no longer filters From); use `--email` to restrict. Unmapped sent mail stays visible for review instead of being dropped at collection.
- Fix ([#182](https://github.com/mbjorke/timelog-extract/issues/182)): anchor nudges for session titles/dirs/branches now open interactive mapping via `gittan map` and post-report follow-up (not git-only empty exit).
- CI: remove unused GitHub Pages deploy workflow (`static.yml`); fix `main` CI file-length gate by extracting doctor table checks.
- CLI (#165): post-report spinner after hours table; skip slow workspace git scan in post-report mapping gate ([#167](https://github.com/mbjorke/timelog-extract/pull/167)).
- Accuracy: treat Claude.ai/Gemini (web) as passive context; calendar-day dedupe for tracked web URLs; zero duration floor for passive-only sessions.
- Sources: **Zed** AI chat collector reads from SQLite database (`~/Library/Application Support/zed/db/threads.db` on macOS, `~/.local/share/zed/db/threads.db` on Linux) with auto-detection of schema, support for seconds/milliseconds/ISO timestamps, and zlib-compressed blob decoding.
- Data safety ([#231](https://github.com/mbjorke/timelog-extract/pull/231)): observed-hours cache (`~/.gittan/observed/`) merges **keep-max** per (project, date) and fails closed on read errors — report runs can never degrade closed months (incident: `docs/incidents/2026-07-01-observed-cache-overwrite-degrades-closed-months.md`).
- Doctor ([#228](https://github.com/mbjorke/timelog-extract/pull/228)): `projects-lint` config-integrity warnings — `slug-customer-conflict` (same slug mapping to different customers mis-buckets hours) and `thin-slug-duplicate`; surfaced in `gittan doctor`.
- Dev: `scripts/gittan_data_autocommit.sh` ([#232](https://github.com/mbjorke/timelog-extract/pull/232)) — versioned auto-commit of `~/.gittan` (commit-only by default; push opt-in). Dev: kanin-loop review harness (`scripts/rabbit_loop.sh`, [#226](https://github.com/mbjorke/timelog-extract/pull/226)) with judgment-based ship gate, board handoff + multi-agent workflow preflight ([#271](https://github.com/mbjorke/timelog-extract/pull/271)); docs→issues generator (`scripts/docs_to_issues.py`, [#243](https://github.com/mbjorke/timelog-extract/pull/243)).

## 0.2.20 - 2026-06-22

- Packaging: **`zstandard`** and **`brotli`** are default dependencies; the optional **`cache-evidence`** extra remains (empty) for backward compatibility. `gittan doctor` and report warnings now suggest reinstall/upgrade instead of `[cache-evidence]`.

## 0.2.19 - 2026-06-15

- Report trust (GH-146): **Cursor agent-turn** evidence from structured logs; **presence-estimated** hours band (Screen Time–capped, display-only); **evidence-check** coverage ratio and codec visibility in report footer; **sanity bounds** for implausible sessions; **project-hour remainder** allocation so CLI-heavy sessions do not drop unattributed hours ([#147](https://github.com/mbjorke/timelog-extract/pull/147)).
- Sources: **Lovable Desktop** cache-mtime + `projects/search` title evidence (GH-145); doctor row for cache readability; merge prefers mapped UUIDs over storage noise ([#148](https://github.com/mbjorke/timelog-extract/pull/148)).
- Sources: **Claude Desktop (Code)** via cached `/events` API and shared Chromium cache reader (`cache-evidence` extra: `zstandard`, `brotli`) ([#141](https://github.com/mbjorke/timelog-extract/pull/141)).
- Sources: opt-in **macOS Calendar** collector with title/code classification and project suggestions ([#136](https://github.com/mbjorke/timelog-extract/pull/136), [#138](https://github.com/mbjorke/timelog-extract/pull/138), [#139](https://github.com/mbjorke/timelog-extract/pull/139)).
- Classification: **activity anchors** (`dir` / `branch` / `label` on events); **`gittan map`**; unified **`top_signals`** in `projects-audit` (hosts + anchors); `projects-anchor` applies host and match-term rules ([#140](https://github.com/mbjorke/timelog-extract/pull/140)).
- Attribution: worktree-invariant project mapping via **git remote slug** (GH-143) ([#144](https://github.com/mbjorke/timelog-extract/pull/144)).
- Cursor: bound retrospective **composer spans** past midnight (no fabricated heartbeats); filter **skills-cursor** sync-manifest timer noise ([#148](https://github.com/mbjorke/timelog-extract/pull/148)).
- CLI: **`--weekly`** ISO week × project pivot view ([#137](https://github.com/mbjorke/timelog-extract/pull/137)); **`gittan status`** git/timelog total-observed columns (repo-time-totals, in [#147](https://github.com/mbjorke/timelog-extract/pull/147)).
- Fix: global timelog post-commit hook no longer fails under `set -u` ([#133](https://github.com/mbjorke/timelog-extract/pull/133)).
- Dev: `scripts/compare_gittan_versions.sh` for pipx vs repo regression compare; **CONTRIBUTING** documents `pip install -e ".[cache-evidence]"`.
- Docs: Cursor evidence ceiling spec; presence-estimated and repo-time-totals task prompts; portable repo skills; `~/.gittan` config access rule ([#134](https://github.com/mbjorke/timelog-extract/pull/134), [#135](https://github.com/mbjorke/timelog-extract/pull/135), [#132](https://github.com/mbjorke/timelog-extract/pull/132)).

## 0.2.18 - 2026-05-30

- Sources: **Google Antigravity IDE** activity via shared VS Code-fork collector ([#127](https://github.com/mbjorke/timelog-extract/pull/127)).
- Sources: **Windsurf** (Codeium/Cognition IDE) activity; Antigravity/shared-collector follow-up from review ([#129](https://github.com/mbjorke/timelog-extract/pull/129)).
- Dependencies: declare **`click>=8.0`** explicitly so CLI imports stay reliable when Typer no longer pulls `click` ([#128](https://github.com/mbjorke/timelog-extract/pull/128)).
- Docs: agent behavior foundation — behavior-contract standard, source evidence policy, collector contract, local evidence shadow log, timelog health monitor, repo agent skills, deprecation/test-weakness inventory ([#130](https://github.com/mbjorke/timelog-extract/pull/130)).
- Docs: informal **kanin** (CodeRabbit) poem archive in `docs/ideas/kanin-poems.md`.

## 0.2.17 - 2026-05-20

- Config: resolve `timelog_projects.json` from canonical `~/.gittan/timelog_projects.json` (or env overrides) instead of the current working directory. `gittan config path`, `gittan doctor`, and reports warn when shadow copies exist (for example `~/timelog_projects.json` or a repo-local file). README and global-timelog runbook updated.

## 0.2.16 - 2026-05-19

- CLI: **`gittan review`** is the canonical URL → project mapping flow (`--json` for read-only candidates). **`gittan triage-map`** is a deprecated alias. Legacy log-cluster cleanup: **`gittan review --uncategorized`** (filters Cursor/IDE tooling noise). Report runs no longer show inline **Mapping suggestions** prompts. Deprecated: **`triage*`**, **`suggest-rules`**, **`apply-suggestions`**.
- Setup / bootstrap: `discover_local_git_repos` has no default repo cap (`limit=None`). Project bootstrap uses **`max_depth=6`** (was 3) under the chosen root so deeper clone paths are discovered; scan status line shows depth and confirms no repo cap.
- Contributor tooling: `scripts/contributor_setup_scenarios.sh projects-audit-trim-sandbox` runs a non-interactive projects-audit → `--write-trim-plan` → `projects-trim --dry-run` chain against a temp config copy; optional `GITTAN_AUDIT_FROM` / `GITTAN_AUDIT_TO` for a richer audit window. `scripts/cli_impact_smoke.sh` also smoke-tests `projects-trim --dry-run` after generating a trim plan.
- CLI: `gittan projects-audit --write-trim-plan PATH` writes a `projects-trim` JSON plan (schema v1) with **candidate** removals pre-filled from rules that had zero hits in the audit window (review before `projects-trim -i`; never auto-applies).
- CLI: `gittan projects-audit` reports per-rule hit counts for `match_terms` / `tracked_urls` over a date window (same deduped collector pool as reports; optional `--json`). `gittan projects-trim` removes explicit rules from `timelog_projects.json` via a small JSON payload (`--dry-run` supported, backup before write).
- CLI: `projects-audit` adds `top_hosts` (frequent http(s) hosts with `anchored` flag vs current rules) and `--max-top-hosts`.

## 0.2.15 - 2026-04-28

- Setup UX: finalized first-time onboarding flow around the 5-step setup sequence (global timelog, bootstrap, mapping, doctor, optional triage) with safer rerun/cancel behavior and clearer customer/project mapping prompts.
- Triage UX: improved interactive date-range handling and machine-safe `--json` behavior; evidence-plan flow remains read-only until explicit `triage-apply` review/apply.
- Mapping candidates: extracted candidate/activity rendering helpers, improved active-owner normalization for domain-style customer names, and kept setup files under policy limits.
- Contributor tooling/docs: added repeatable contributor setup scenarios, release pre-merge planning notes, and updated docs formatting/consistency across runbooks/spec references.
- Quality and review follow-up: resolved PR review findings (markdown hygiene, setup path validation, hero key naming clarity, targeted regression tests) to keep release branch merge-safe.

## 0.2.14 - 2026-04-26

- Brand assets: add canonical Bee, Blueberry, pair, touch icon, and OG SVG sources under `docs/brand/marks/`; regenerate root favicon/touch/OG assets from SVG with Bee-only favicons and pair marks kept for Blueberry association.
- CLI / UX: realign terminal palette and command heroes with the public Gittan brand; `status`, `doctor`, `report`, and source summaries now use evidence/review/approval language and shared honey/blueberry/success tokens.
- Cast player pipeline: add `gittan cast` and `CastWriter` for asciicast v3 files with Gittan semantic `"g"` events plus plain terminal fallback output.
- Cast quality: use presentation timing by default, include fallback text tables for terminal playback, and write UTF-8 JSON lines without escaping arrows or Nordic characters.
- Tests: cover cast writer timing, fallback table output, UTF-8 serialization, and command-level `.cast` generation.

## 0.2.13 - 2026-04-25

- Landing/demo: `gittan.html` now uses honest private-beta positioning around local evidence, project-config onboarding, and observed/classified/approved time instead of automatic billing claims.
- Live terminal demo: deterministic mock output now supports a stable demo flow (`gittan doctor`, `gittan report --today --source-summary`, and `gittan report --today --format json`) with Truth Standard language.
- Demo API: add a Cloudflare Worker implementation for the sandbox terminal API (`/demo/health`, `/demo/sessions`, `/demo/sessions/{id}/exec`) plus deployment runbook for `api.gittan.sh`.
- Marketing: consolidate Substack draft material into `[docs/marketing/dais-substack-article-gittan-v3.md](docs/marketing/dais-substack-article-gittan-v3.md)`, update the docs index to that current draft, add hero image brief, and remove older duplicate article drafts.
- Triage JSON: `gittan triage --json` `top_sites` now include optional local timestamp anchors (`first_seen_local`, `last_seen_local`, `sample_window_local`) for faster onboarding decisions without exposing page titles/paths.
- CLI / UX: **triage** JSON plan adds `question`, `choices`, and per-suggestion `tags` (mobile/inbox); new `gittan triage-apply` applies a validated `decisions` JSON to `timelog_projects.json` (`tracked_urls` / `match_terms`) with backup + `--dry-run`.
- Docs: `[docs/runbooks/gittan-triage-agents.md](docs/runbooks/gittan-triage-agents.md)` — triage JSON extensions + `triage-apply` contract (distinct from `triage --json` output).
- CLI / UX: `gittan jira-sync` always prints one `Next:` line after the summary (including successful posts and empty candidate runs); no-candidate / no-unresolved runs hint to widen the range or add issue keys in git metadata.
- Docs: `[README.md](README.md)` — optional Homebrew tap path + link to `[docs/runbooks/homebrew-tap.md](docs/runbooks/homebrew-tap.md)`; `[docs/runbooks/cli-polish-backlog-release-1-0.md](docs/runbooks/cli-polish-backlog-release-1-0.md)` — recorded decision answers for Q1–Q4.

## 0.2.12 - 2026-04-19

- Docs: `[AGENTS.md](AGENTS.md)` + `[README.md](README.md)` — document full **worklog path resolution** (`--worklog`, config `worklog`, cwd `TIMELOG.md`, then `<current_repo_root>/TIMELOG.md` via Git); `[core/report_service.py](core/report_service.py)` uses `[runtime_workspace_root()](core/workspace_root.py)` for that repo root in reports (aligned with `gittan doctor`).
- Docs: `[docs/business/github-sponsors-profile.md](docs/business/github-sponsors-profile.md)` — "install ergonomics" wording (replace nonstandard "ergonomy").
- Docs: `[docs/marketing/dais-substack-article-gittan-origin.md](docs/marketing/dais-substack-article-gittan-origin.md)` — Data & AI Stockholm Substack draft (origin story + DAIS author guidelines checklist); `[docs/README.md](docs/README.md)` index link.
- Docs: `[docs/marketing/stage-demo-speaker-notes.md](docs/marketing/stage-demo-speaker-notes.md)` — short stage script (three sentences + install one-liners) for large-audience demos.
- Docs: `[docs/runbooks/homebrew-tap.md](docs/runbooks/homebrew-tap.md)` + `[packaging/homebrew/README.md](packaging/homebrew/README.md)` — sketch for a custom Homebrew tap (`brew tap …/gittan`) before PyPI-first demos; `brew create --python` workflow and presentation fallback.
- Docs: `[README.md](README.md)` — clearer narrative flow (intro, Documentation, Contributing, Feedback); Contributing keeps seven parallel bullets + AGENTS pointer; less telegraphic tone.
- Docs: cross-link `[docs/product/vision-documents.md](docs/product/vision-documents.md)` from `[docs/README.md](docs/README.md)`, `[CONTRIBUTING.md](CONTRIBUTING.md)`, and `[AGENTS.md](AGENTS.md)` so product precedence is discoverable from contributor entry points.
- Docs: removed **Blueberry** / parent-site references from `docs/` and neutralized `[CONTRIBUTING.md](CONTRIBUTING.md)` license line (canonical names remain in `[LICENSE](LICENSE)`); funding accounts stay in `[.github/FUNDING.yml](.github/FUNDING.yml)` only.
- Docs: branch workflow is `task/* -> main` (no standing `dev` on `origin`); updated `[BRANCH.md](BRANCH.md)`, `[CONTRIBUTING.md](CONTRIBUTING.md)`, `[docs/runbooks/ci.md](docs/runbooks/ci.md)`, `[AGENTS.md](AGENTS.md)`, task prompts; `[docs/decisions/main-dev-branch-protection-and-release-gate.md](docs/decisions/main-dev-branch-protection-and-release-gate.md)` marked superseded in part; `[docs/runbooks/dev-main-alignment.md](docs/runbooks/dev-main-alignment.md)` scoped to forks / if `dev` is reintroduced.
- Docs: `[README.md](README.md)` — tighter structure (quick install, first run, docs index); test gate `bash scripts/run_autotests.sh`; no sponsor/parent-company copy (funding remains in `[.github/FUNDING.yml](.github/FUNDING.yml)` only).

## 0.2.11 - 2026-04-18

- Docs: Screen Time gap runbook (`[docs/runbooks/screen-time-gap-analysis.md](docs/runbooks/screen-time-gap-analysis.md)`); working notes (`[docs/product/future-notes-2026-04.md](docs/product/future-notes-2026-04.md)`) — AI help scope, calibration staging, Jira-style timestamp / analytics ideas, integration-layer licensing notes; `[docs/product/accuracy-plan.md](docs/product/accuracy-plan.md)` and `[docs/product/vision-documents.md](docs/product/vision-documents.md)` updated; README documentation map extended.
- CLI / UX: Realign `[outputs/terminal_theme.py](outputs/terminal_theme.py)`, `[outputs/terminal.py](outputs/terminal.py)`, `[outputs/cli_heroes.py](outputs/cli_heroes.py)` with `[docs/product/terminal-style-guide.md](docs/product/terminal-style-guide.md)` — calm lavender hierarchy and shared tokens; table `header_style` and doctor status line use `[STYLE_LABEL](outputs/terminal_theme.py)` instead of hardcoded accent hex; command heroes use `STYLE_LABEL` + `STYLE_MUTED` tagline.
- Docs: agent review contract (`[docs/decisions/agent-review-contract.md](docs/decisions/agent-review-contract.md)`) — CodeRabbit vs executor scope, Gittan path bounds, GitHub Copilot CLI remote (`copilot --remote`) pointers; `[AGENTS.md](AGENTS.md)` cross-link.
- Changelog: backfill missing **[0.2.5](https://github.com/mbjorke/timelog-extract/pull/48)** section for **0.2.x** continuity.

## 0.2.10 - 2026-04-16

- Calibration: added deterministic A/B/C experiment harness for CI (`core/cli_experiments.py`, `scripts/run_cli_experiments_ci.py`) with fixture scorecards and a report-only `cli-experiments` CI job.
- Reconciliation: added March invoice reconciliation and unified calibration reports (`core/march_reconciliation.py`, `core/march_calibration.py`, `scripts/run_march_reconciliation.py`, `scripts/run_march_calibration_report.py`) including grouped invoice support for customer-level invoice rows.
- Screen Time analysis: introduced dedicated gap analysis (`core/screen_time_gap_analysis.py`, `scripts/run_screen_time_gap_analysis.py`) with day-level coverage metrics and project-allocated signed gaps.
- Demo/Copilot hardening: fixed remaining CodeRabbit findings for demo HTTP request-body validation, Copilot CLI log collector resilience, deterministic Copilot tests, and screen-time coverage edge cases.
- Docs/ops: expanded calibration and release workflow docs and reinforced low copy-paste maintainer flow and agent quality gates.

## 0.2.9 - 2026-04-16

- CLI / UX: command heroes (`outputs/cli_heroes.py`), `ux-heroes` subcommand, shared terminal theme usage; decision docs under `docs/decisions/` (CLI UX guidelines, Copilot terminal reference); post-commit hook script split into `core/global_timelog_hook_script.py` (500-line policy).
- DX: `.cursor/rules/pre-push-quality-gate.mdc` (always-on) + `AGENTS.md` fast-path step 6 — run `run_autotests.sh` (and optional CodeRabbit CLI) before `git push`; optional `scripts/git-hooks/pre-push.sample`.
- Live terminal sandbox **P0:** `core/live_terminal_demo_contract.py` — frozen allowlist + `DEMO_SANDBOX_DENIED_MESSAGE` for the public demo (spec § Command contract).
- Live terminal sandbox **P1:** stdlib HTTP sketch — `POST /demo/sessions`, `POST /demo/sessions/<id>/exec` (JSON `{"line":...}`), `GET /demo/health`; allowlist enforced in `demo_exec_line`; deterministic stub output only (`python3 scripts/live_terminal_demo_server.py`).
- Collectors: **GitHub Copilot CLI** — reads timestamp lines from `~/.copilot/logs` (or `COPILOT_HOME`); `gittan doctor` shows directory/log status.
- Tooling: `scripts/cli_impact_smoke.sh` bundles the default agent inline CLI smoke loop (`-V`, `report --today --source-summary --quiet`, `ux-heroes`).
- Docs: `docs/live-terminal-sandbox/README.md` phase checklist for the public live-terminal demo (see spec cross-link).

## 0.2.8 - 2026-04-15

- CLI: **A/B rule suggestions** from uncategorized clusters — `gittan suggest-rules --project "…"` (preview + writes `timelog_projects.ab-suggestions.json`), `gittan apply-suggestions --option A|B [--confirm]`, and `gittan review --uncategorized --ab-suggestions` (optional interactive apply). Option **A** prefers strong URL/domain anchors and low-ambiguity repeated terms; **B** adds medium-confidence and route-style tokens. Impact preview shows +events, +hours, and uncategorized delta; config writes require confirmation and use a timestamped backup plus `save_projects_config_payload`.
- Classification: `tracked_urls` fragments now contribute to `classify_project` scoring when they appear in the same haystack as match terms (e.g. Chrome `url` + `title`), so suggested domains affect reports consistently.
- Collect **Lovable Desktop** activity from app-local storage on macOS: prefer Chromium `History` when present, and fall back to Local/Session/IndexedDB signal files when `History` is absent (still respects `--chrome-source`; classification remains URL/title-based).
- Site: removed the mock/live-replay terminal block from `gittan.html` to prioritize stable readability while a secure live terminal architecture is implemented.
- Docs: added `docs/specs/live-terminal-sandbox-demo.md` describing a deployable, allowlisted sandbox terminal design for interactive website demos.
- Site branding: favicon delivery now includes explicit `favicon-16x16.png` and `favicon-32x32.png` links/assets in addition to ICO fallback for broader client compatibility.

## 0.2.7 - 2026-04-14

- Setup UX: improved repository scope wording in `gittan setup` to reduce decision friction:
  - `All repositories (fastest, recommended)`
  - `Choose specific repositories (slower, advanced)`
- Setup UX: added clear scan progress output for the "scan and choose" flow, including per-root candidate counts and a scan-complete summary.
- Setup UX safety: when scan finds no repos, setup now shows a clear fallback message and continues safely with all-repositories scope (no perceived dead-end).
- Discovery filtering: tightened repository scan filtering to skip obvious noise/internal paths such as `.claude`, `.tmp`, `.cache`, `worktrees`, `vendor`, `imports/import`, and temp/cache variants.
- Discovery quality: avoid confusing nested duplicates where a parent repository already covers a nested path.
- Discovery robustness: repository scan now gracefully handles permission errors while traversing directories.
- Tests: expanded setup/discovery regression coverage in `tests/test_setup_repo_bootstrap.py` and added new setup selection UX tests in `tests/test_setup_scope_selection.py`.

## 0.2.6 - 2026-04-14

- Docs: `docs/contributing/agent-task-handover-prompt.md` — copy-paste **release-candidate / onboarding** agent prompt (RC tag format, PyPI tag workflow caveat, worktrees, `coderabbit review`, `gh pr` deduplication, A/B notes). `AGENTS.md`: link to that doc; **CodeRabbit CLI** examples updated to `coderabbit review --base main`.
- CI: `static.yml` — minimal workflow `permissions`; `pages: write` + `id-token: write` only on `deploy`. Shared site build in `scripts/prepare_static_site.sh` (verify + deploy). `gittan doctor`: shell-agnostic PATH hints; narrow `except` + `logging` when probing pip `--user` bin.
- Docs: **user feedback** via **[GitHub Discussions](https://github.com/mbjorke/timelog-extract/discussions)** (`README.md`, `CONTRIBUTING.md`, `docs/ideas/opportunities.md`, `docs/business/linkedin-pilot-posts.md`) — replaces removed `friend_trial/FEEDBACK_TEMPLATE.md`.
- UX: `gittan doctor` now reports **CLI / PATH** (`gittan` on `PATH`, pip `--user` bin, pipx `~/.local/bin`) with copy-paste **export** / **pipx ensurepath** hints. README + `gittan.html` recommend **pipx** first on macOS to reduce "command not found: gittan" after install.
- Onboarding: `gittan doctor` now ends with concrete next steps based on the current machine state, including when to run `gittan setup`, `gittan projects`, `pipx ensurepath`, or a first `gittan report --today --source-summary`.
- Onboarding: `gittan setup` now ends with copyable next steps after the summary table so the user can move directly from dry-run or setup completion to a useful first report.
- Onboarding: project bootstrap is now Git-aware when `gittan setup` has to create `timelog_projects.json`, seeding project name, customer, and starter `match_terms` from the local repo and `origin` remote when available.
- Diagnostics: `gittan doctor` now warns when the current repo's Git cues are not covered by any configured project's `match_terms`, with suggested terms to add in `gittan projects`.
- Tests: regression coverage for onboarding next-step guidance in both helper-level unit tests and CLI smoke tests.
- CI: GitHub Pages — PRs to `main` run `verify-static-site` when landing-page assets change; **production deploy** remains **push to `main`** or `workflow_dispatch`. Docs: `docs/runbooks/ci.md`, `AGENTS.md` (why PRs show "not deployed" until merge). **AGENTS.md:** CodeRabbit **hourly review** limits and when to use CLI vs `@coderabbitai`.
- Site: `gittan.html` quick start aligned with `README.md` (PyPI `pip install`, pipx / editable fallback, `setup --dry-run`, first report `--source-summary`); removed misleading "under 60 seconds" vs 2-minute wizard contradiction. Tests: `test_quick_start_cli_commands_finish_within_60_seconds_each` (`tests/test_cli_regression_smoke.py`) — after install, `-V`, `setup --dry-run`, and `doctor` each complete within **60s** (pip install timed separately via CI **package** job).
- Removed **Phase 0 friend trial** scaffolding: `scripts/friend_trial.py`, `friend_trial/FEEDBACK_TEMPLATE.md`, and the `timelog-friend-trial` console script entry (`pyproject.toml`). README / `docs/product/terminal-i18n.md` updated.

## 0.2.5 - 2026-04-14

- Historical release backfill: this line tracks the tagged `v0.2.5` release point between `v0.2.3` and the later onboarding/setup series.
- Release prep: finalized `0.2.5rc1` onboarding guidance and related docs polish before the `0.2.6` onboarding improvements.
- PyPI/onboarding continuity: carried forward the `0.2.4` metadata and PATH guidance improvements that made installation and first-run doctor/setup flows more predictable.

## 0.2.4 - 2026-04-13

- **PyPI project page:** README hero image now uses a stable `raw.githubusercontent.com` URL so the logo renders on [the PyPI description](https://pypi.org/project/timelog-extract/) (relative paths do not work there). Added `[project.urls]` — `Homepage` (`gittan.sh`), `Repository`, `Issues`.

## 0.2.3 - 2026-04-13

- **Package version 0.2.3** — first **PyPI upload** milestone: maintainers publish sdist + wheel via GitHub Actions (tag `v0.2.3` or manual workflow run) after [trusted publishing](https://docs.pypi.org/trusted-publishers/) is configured for this repository.
- CI: new **package** job builds sdist/wheel with `python -m build` and smoke-installs the wheel (`timelog-extract -V`, `gittan -V`).
- Packaging: include the `outputs` package in the wheel/sdist (`setuptools` `packages.find`) so installed CLIs import `outputs.terminal_theme` and related modules.
- Docs: `docs/runbooks/versioning.md` and `docs/runbooks/ci.md` updated for the publish workflow.
- README: reorganized — **install** (`pipx` / `pip` / editable clone) at the top, short **get started**, command cheat sheet, compact troubleshooting; removed the long inline doc inventory (see `docs/product/vision-documents.md`).
- **Brand / site:** **Rabbit-v2** canonical masters; removed **steward** / **rabbit-pot** / `variants/` experiments. `gittan-logo.png` at repo root (768x768 square crop, pixel-crisp) for `gittan.html` hero and social/preview use; **nav** uses a two-part mark — mini **terminal review rabbit** (same beats as the demo: `(\/)` -> `(..)` -> `><` -> `\`, staggered CSS reveal, respects `prefers-reduced-motion`) plus a **pixel-style wordmark** (Press Start 2P). `scripts/build_brand_assets.sh` generates favicon, README icon, `gittan-logo.png`, `og-image.png`; Pages workflow publishes the static assets. Docs: `docs/brand/README.md`, `IDENTITY.md`, `VISION_DOCUMENTS.md`, root `README.md`, `outputs/gittan_banner.py` docstring.

## 0.2.2 - 2026-04-13

- Setup safety: `gittan setup` now treats malformed `timelog_projects.json` as recoverable state, creates a timestamped backup (`timelog_projects.backup-YYYYMMDD-HHMMSS.json`), and only then recreates a minimal config.
- Tests: added setup regression coverage for valid-config keep behavior and invalid-config backup/recreate flow (`tests/test_setup_projects_config.py`).
- Docs/policy: clarified role split where `TIMELOG.md` remains human-readable local work journal while `timelog_projects.json` is critical configuration that should have an external backup.
- Pages/social: added site assets `favicon.ico` and `og-image.png`, added Open Graph/Twitter/fav icon meta tags in `gittan.html`, and updated Pages workflow to publish the assets.
- Versioning: moved release line to **0.2.2** and dev fallback to `0.2.2-dev` (`pyproject.toml`, `core/cli_options.py`).

## 0.2.1 - 2026-04-12

- **Package version 0.2.1** — documentation and GTM housekeeping; maintainer checklist: `docs/runbooks/versioning.md`.
- Distribution: **PyPI publication** planned for a near release (target **0.2.3**) so end users can run `pip install timelog-extract` instead of cloning and using `pip install -e .` only. README Quick Start and `docs/runbooks/versioning.md` describe the plan until upload.
- Docs: optional **ActivityWatch** integration backlog (`docs/sources/activitywatch-integration.md`); linked from `docs/product/vision-documents.md` and deferred list in `docs/product/v1-scope.md`.
- Docs: manual QA matrix for **0.2.x** (`docs/runbooks/manual-test-matrix-0-2-x.md`); indexed in `docs/product/vision-documents.md`.
- Docs: **sources and flags** (`docs/sources/sources-and-flags.md`); linked from `README.md` and `docs/product/vision-documents.md`.
- Docs: **AI-assisted project config** vision (`docs/sources/ai-assisted-config.md`); indexed in `docs/product/vision-documents.md` and `README.md`.
- Docs: `BRANCH.md` — `main` is branch-protected; use feature branches + PR. Linked from `README.md`, `AGENTS.md`.
- Docs: `docs/runbooks/ci.md` — CI overview, branch protection, and workflow; `README.md`, `AGENTS.md`, `CONTRIBUTING.md`, `docs/product/vision-documents.md` updated for definitive wording.
- Docs: `docs/ideas/opportunities.md` (product/GTM working notes) and `docs/meta/private-local-notes.md`; gitignore `private/` for local business-only files. OPPORTUNITIES also lists maintainer links for GitHub Funding (`.github/FUNDING.yml`), Discussions (announcements), issue templates, and Social preview (Open Graph sizes); `repository-open-graph-template.png` (1280x640) at repo root as the template asset (upload a finalized image in GitHub Settings when a logo exists).

## 0.2.0 - 2026-04-11

- **Package version 0.2.0** — merge to `main` with large CLI-first and licensing changes; maintainer checklist for future bumps: `docs/runbooks/versioning.md`.
- Core: inclusive preset ranges for last 3/7/14/30 days (`report_runtime`, `cli_prompts`, `status`); `--quiet` collection now fills `collector_status` like non-quiet runs; `gittan status` exits non-zero on report errors and guards missing date range.
- CLI: `gittan doctor` checks default config/worklog under **repo root** (not CWD); `sources` passes all timeframe presets into `TimelogRunOptions`; `projects` exits on JSON read/parse errors; `as_run_options` rejects unknown keys (fail fast).
- Code review follow-up: Ruff-safe `get_source_color`, sorted `core.cli.__all__`, `VISION.md` roadmap wording for cloud agents, `V1_TAG_ANNOTATION_DRAFT.md` payload version label, `gui_preview.html` label `for=` attributes, test import from `cli_options`, ASCII hyphen in banner tagline, `SPONSORSHIP_TERMS` Patreon URL note.
- License: repository licensing direction is now **GNU GPL-3.0-or-later**; older source-available/sponsorship-license notes remain historical context only.
- Terminal: ASCII **Gittan** banner (`outputs/gittan_banner.py`) — playful “feeds the review rabbit” header above the report panel.
- CI: use `typing.Annotated` from the stdlib in CLI modules (Python 3.9+) instead of `typing_extensions`, which is not a declared dependency.
- Docs: `LICENSE_GOALS.md` (license intent); vision updates — **local-first** reframed to allow optional **cloud-agent** metadata via user-approved connectors; **10× / one-year** sustainability bar noted in `PATREON_POSITIONING.md`.
- Docs: `LICENSE_DECISION_MATRIX.md` (MIT / Apache / AGPL / Elastic vs Gittan).
- Docs: `V1_SCOPE.md` — **cloud-agent platform connectors** explicitly **post-v1 / backlog** so vision copy does not imply shipped scope.
- **License:** project licensing is **GNU GPL-3.0-or-later** (repository `LICENSE`).
- Terminal/PDF: English report output across terminal summary and invoice PDF labels; session preview shows **at least one line per source** when possible (then fills to 5 lines). See `docs/product/terminal-i18n.md` for remaining i18n backlog.
- CLI: optional **GitHub** source — public user events (`/users/{login}/events/public`) when `--github-source on` or `auto` with `--github-user` / `GITHUB_USER`; optional `GITHUB_TOKEN` for rate limits. Sparse for old ranges (API keeps ~300 recent events). HTTP `User-Agent` uses the installed package version.
- Docs: incident write-up `docs/incidents/2026-04-09-timelog-timestamp.md`; regression test `tests/test_agents_timelog_policy.py` locks TIMELOG clock-time rules in `AGENTS.md`.
- CLI: `--format json` emits a versioned truth payload (sessions + events + metadata) to stdout; `--json-file`, `--report-html`, and `--quiet` supported. HTML report is a single self-contained file with an embedded payload.
- CLI: `--narrative` prints a rule-based executive summary in English after the report (local, no LLM).
- CLI: `-V` / `--version` prints `timelog-extract` and the package version from metadata (fallback `0.2.0-dev` when not installed).

## 1.0.0 - Draft (CLI-first)

Why this release matters:

- makes local-first AI-era time reconstruction practical via one reliable CLI/script flow,
- provides a stable engine API payload contract (`schema: timelog_extract.truth_payload`, `version: 1`),
- keeps optional extension UX separate from core v1 reporting reliability.

## 0.1.0 - 2026-04-08

- Added pre-phase agentic code evaluation report in `docs/legacy/agentic-evaluation.md`.
- Simplified core orchestration in `timelog_extract.py`:
  - `collect_all_events()`
  - `filter_included_events()`
  - centralized invoice output path helper.
- Added Phase 0 friend-trial runner and feedback template.
- Added GUI-first Cursor extension scaffold with setup wizard and run commands.
- Added scope and privacy/security docs for public release planning.
- Added baseline CI workflow and repository README/license/changelog.
- Added dedicated CI unittest step running `scripts/run_autotests.sh` after smoke run.
- Added module/class/test-method docstrings in compatibility tests for clearer coverage.

