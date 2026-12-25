# Ask about your hours in an AI chat (`gittan mcp`)

`gittan mcp` is a small server on your own computer that an AI app starts by
itself. With it you can ask Claude Desktop, Claude Code or Cursor things like:

- How many hours did I work last week, per customer?
- Which days in November still need my approval? Monday was right, Tuesday was 3 hours.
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
| `gittan_invoice_basis` | Approved hours for one customer as rows, without prices | no |
| `gittan_pending_sessions` | AI chats without a project | no |
| `gittan_bind_session` | Saves which project a chat was for | your answer |
| `gittan_list_projects` | Projects and their customers | no |

Hours are the ones the web view (`gittan serve`) shows, so approving in the chat
and approving on screen is the same thing. A session that touched several
projects counts for the one with most of its time; the table in `gittan report`
splits it instead, so a single project can differ there while the total is the same.

## What leaves your computer

- What a tool answers goes to the AI app you asked in, and to the company that
  runs its model. That is dates, hours, project names and customer names. The
  names of your AI chats are included when you ask what you did. The list of chats
  without a project has their names too, or the first line of a chat without a name.
- Text from your mail, calendar and web pages is not in any answer.
- Gittan itself sends nothing. Reading the hours is the same as `gittan report`,
  which asks GitHub for your activity if you have set a GitHub username.
- The server has no accounting keys and cannot make an invoice. The assistant can
  pass the rows to your accounting tool's own connection, as a draft.

## Who decides

The two tools that save something need your answer word for word, and it is stored
with the record (`answer_quote`, `via: "mcp"`). An assistant could still write an
answer you never gave. Let the app ask before it runs those two tools, and look
at the days in the web view if something seems off. Changing an answer adds a new
record; nothing is overwritten.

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
