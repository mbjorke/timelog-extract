# Gittan for Claude

Ask Claude "what should I invoice?" and get an answer built on what you actually did.

[Gittan](https://gittan.sh) is a free program that reads the traces your work leaves
on your own computer, such as AI chats, editors, browser history and commits, and
suggests hours per customer. This plugin connects Claude to it and teaches Claude the
way from suggested hours to an invoice basis.

## What you can say

- "Close the week." Claude shows last week per customer, asks if it is right and saves your answer.
- "I also had a two hour meeting with Customer A on Tuesday." Claude adds it to your hours.
- "How many hours did Customer A get in November?"
- "What should I invoice?" Claude collects your approved hours as rows with date,
  description and hours. If your accounting tool is connected to Claude, it can put
  them in a draft there after you say yes.
- "Write the email to Customer A for November." Claude writes what the hours went to, in the
  way you usually write to that customer, and a list per day if you want one. You send it yourself.
  If an email tool is connected to Claude and you ask for it, Claude can save it there as a draft.

## It asks while you remember

When you start a chat in Claude Code and Gittan cannot tell from the folder, repository
or branch which project it is for, Claude asks once, at the end of its first reply. Your
answer counts for that chat only. Say that it is private, or ignore the question, and
nothing is saved and it is not asked again in that chat. Needs a Gittan newer than 0.10.0;
with an older one nothing is asked.

To turn it off, add `"ask_about_chats": "off"` to `timelog_projects.json`.

## What you need

Gittan on the same computer, in a version that has `gittan mcp` (0.8.0 or newer).
The plugin starts the program you installed. It does not download or install anything.
It looks on the PATH and in `~/.local/bin`, `/opt/homebrew/bin` and `/usr/local/bin`.
If yours is somewhere else, put its folder on the PATH.

| Where you use Claude | What to do |
| --- | --- |
| Claude Code | Install the plugin |
| Cowork, on your computer | Install the plugin |
| Ordinary chats in the Claude desktop app | Does not work from the plugin, because they cannot start a plugin's program. Use Cowork |
| Windows | Does not work from the plugin, whose start file is for Mac and Linux |
| The web and phones | Does not work, because the hours are on your computer |

In Claude Code:

```bash
claude plugin marketplace add mbjorke/timelog-extract
claude plugin install gittan@gittan
```

In the Claude app: **Customize > Plugins > Add > Add marketplace**, then the address
`https://github.com/mbjorke/timelog-extract`.

If you connected Gittan to Claude yourself before, you may see its tools twice in Claude
Code or Cowork. That does no harm, and Claude uses the connection you made.

An app opened from the Dock does not see `GITTAN_HOME` or `GITTAN_PROJECTS_CONFIG` from
your shell, so the plugin then reads the standard folder, `~/.gittan`.

## What it runs, reads and sends

- **Runs** `gittan mcp` on your computer, through `server/start.sh`. When a Claude Code
  chat starts it also runs `gittan chat-start`, through `hooks/chat-start.sh`. That takes about a
  second or less and then ends. Nothing runs in the background after Claude closes it.
- **Reads** what Gittan reads. If you have set a GitHub user name in Gittan, it asks
  GitHub for your activity, as `gittan report` does.
- **Sends** what a tool answers to Claude: dates, hours, project names and customer
  names. Names of your AI chats are included when you ask what you did, and in the list of
  chats without a project. The words and web addresses in your sorting
  rules are included when you ask why hours landed on a customer, and titles of web
  pages if you ask to see them.
  The question about a new chat gives Claude the names of your projects.
- **Can put a draft in another service**, only when you say yes: an invoice draft in your
  accounting tool, or an email draft in your email tool.
- **Saves** your approvals, corrections, added time and changed sorting rules in Gittan's own folder
  on your computer, together with your answer word for word. Rules are backed up first.
  The ids of chats it has asked about are kept there too, so that it asks only once.
- **Never** makes or sends an invoice by itself. Gittan has no prices and no keys to
  your accounting.

More detail and help when something does not work:
[Ask about your hours in an AI chat](https://github.com/mbjorke/timelog-extract/blob/main/docs/runbooks/gittan-mcp.md).

## License

GPL-3.0-or-later, like Gittan.
