# Ask about your hours in an AI chat (`gittan mcp`)

`gittan mcp` is a small server on your own computer that an AI app starts by
itself. With it you can ask Claude Desktop, Claude Code or Cursor things like:

- How many hours did I work last week, per customer?
- Which days in November still need my approval? Monday was right, Tuesday was 3 hours.
- I also had an hour's meeting with Customer A on Tuesday.
- Give me the invoice basis for Customer A, November.

## Connect it

| App | Command | Then |
| --- | --- | --- |
| Claude Desktop | `gittan mcp-setup claude-desktop` | Quit and reopen Claude |
| Claude Code | `gittan mcp-setup claude-code` | Start a new session |
| Cursor | `gittan mcp-setup cursor` | Reopen Cursor |
| Another app | `gittan mcp-setup` prints what to paste | |

`--dry-run` shows what would change and `--remove` disconnects again. The app's
other settings are kept, and the settings file as it was is saved next to it as
`*.before-gittan`.

It works in apps that can start a program on your computer. Chats on the web or
on a phone cannot.

### Or install the plugin

The plugin in [`claude-plugin/`](../../claude-plugin/README.md) makes the same
connection in Claude Code and in Cowork on your computer, and teaches Claude the way
from "what should I invoice?" to an invoice basis. Ordinary chats in Claude Desktop
get only the second half from it, so run `gittan mcp-setup claude-desktop` for them.

## What the assistant can do

| Tool | Does | Saves anything |
| --- | --- | --- |
| `gittan_report` | Hours per project and day for a period | no |
| `gittan_reported_proposals` | Days you have not approved yet | no |
| `gittan_reported_confirm` | Saves your answer: right, other hours, or leave out | your hours |
| `gittan_add_time` | Adds work Gittan could not see, such as a meeting | your hours |
| `gittan_invoice_basis` | Approved hours for one customer as rows, without prices | no |
| `gittan_pending_sessions` | AI chats without a project | no |
| `gittan_bind_session` | Saves which project a chat was for | your answer |
| `gittan_explain_hours` | Why hours landed on a project | no |
| `gittan_sorting_rules` | The words and web addresses that sort hours, and which are risky | no |
| `gittan_preview_rule_change` | Which hours a rule change would move | no |
| `gittan_save_rule_change` | Saves the change you saw, with a backup | your rules |
| `gittan_list_projects` | Projects and their customers | no |

Hours are the ones the web view (`gittan serve`) shows, so approving in the chat
and approving on screen is the same thing. A session that touched several
projects counts for the one with most of its time; the table in `gittan report`
splits it instead, so a single project can differ there while the total is the same.

### Meetings, calls and other work Gittan cannot see

Say what you did, which day and how long: "I had an hour's meeting with Atlas on
Tuesday." The assistant saves it as approved time, and what you did becomes the text
on the invoice basis. "The meeting was two hours" and "remove the meeting" work too.
If Gittan already saw part of that work, correct the day's hours instead, so that it
is not counted twice.

### Older periods

Many apps delete their history after about a month. Gittan keeps its
own copy on your computer and counts it, here and in the web view. With
`"shadow_log": "off"` in `timelog_projects.json` it adds nothing more to that copy, and
the assistant is told that old hours may be too low, as it is for days before the copy
began. `gittan evidence --erase` deletes what is already kept.

### Hours on the wrong customer

You do not need to know the rules. Say it as you see it: "The Supabase work on
Thursday was for Atlas, not Northwind." The assistant finds the word or web address
that sorted it, shows which hours would move, and saves the change when you agree.
"Undo that" works too.

Gittan points out two kinds of risky rules by itself: a web address that every
customer's work passes through, such as `supabase.com/dashboard`, and a word or
address that belongs to two customers. Hours you have approved stay as they are.

### When the app can also run commands

An app that has a terminal, or an extension such as Desktop Commander, may run
`gittan report` there instead. Say "use the Gittan tools" once. The app shows which
tool it used; the ones here start with `gittan_`.

## How you write to each customer

Put your rules for a customer in `~/.gittan/invoice/customers/<name>.report.md`, next to
the customer's `.yaml` file and with the same name. Plain text, in your own words:

```
To: Kim. Sign with: Best, Alex
Round each day to a quarter of an hour.
Upkeep is covered by the monthly fee up to 3 h. List it apart from the rest.
Offer the day list only if they ask.
```

Then "write the email to Customer A for November" follows them. Without the file the
assistant asks. Rules for the wording of invoice lines go in `<name>.style.md`.

## What leaves your computer

- What a tool answers goes to the AI app you asked in, and to the company that
  runs its model. That is dates, hours, project names and customer names. The
  names of your AI chats are included when you ask what you did. The list of chats
  without a project has their names too, or the first line of a chat without a name.
- Titles of web pages are included only when you ask why hours landed on a project,
  or to see which pages a change would move. Your sorting rules are included when you ask about them.
- Your own rules for writing to a customer, and invoice lines you accepted for that
  customer before, are included when a text to the customer or a draft invoice is to be written.
  Sums of money in the rules are replaced by "…" when a currency stands beside them (write
  "95 EUR an hour", not "95 an hour", or leave prices out), and lines with hours or money are left
  out of the earlier lines.
- Text from your mail and calendar is not in any answer, and neither are the
  addresses of the pages you visited. Webmail and web calendars are recognised by
  their address (`mail.`, `/webmail`, `outlook.`...); one at an unusual address counts
  as an ordinary web page.
- Gittan itself sends nothing. Reading the hours is the same as `gittan report`,
  which asks GitHub for your activity if you have set a GitHub username.
- The server has no accounting keys and cannot make an invoice. The assistant can
  pass the rows to your accounting tool's own connection, as a draft.

## Who decides

The tools that save something need your answer word for word, and it is stored
with the record (`answer_quote`, `via: "mcp"`). An assistant could still write an
answer you never gave. Let the app ask before it runs those tools, and look
at the days in the web view if something seems off. Changing an answer adds a new
record; nothing is overwritten. A changed rule is saved in `timelog_projects.json`
after a backup next to it, and `rule-changes.jsonl` keeps what was changed, your
answer and how to undo it.

## When it does not work

- **The app does not list Gittan:** quit it completely and open it again. Run
  `gittan mcp-setup <app>` once more if you have moved or reinstalled Gittan.
- **Fewer hours than in the web view (Mac):** macOS gives access to Mail and Calendar
  per app, and here it is the AI app that starts Gittan, not your terminal. Allow it
  under System Settings > Privacy & Security > Full Disk Access, or approve those
  days in the web view.
- **GitHub work is missing:** the app does not see variables from your shell.
  `gittan mcp-setup` copies your GitHub user name, but never your `GITHUB_TOKEN`.
  Save that key under Settings in the web view.
- **The first question is slow:** Gittan reads all sources for the period, which can
  take a minute. Follow-up questions about the same period are quick. Saving an
  answer reads those days again, so that hours that changed meanwhile are not approved.
- **"This app does not tell Gittan which chat it is in":** only Claude Code does.
  Elsewhere, ask for chats without a project and point at the one you mean.
- **A chat without a project is not in the list:** only coding chats can be given a
  project here (Claude Code, the Code tab in Claude Desktop, Cursor). An ordinary
  chat in Claude Desktop gets its project from the project's match terms.
