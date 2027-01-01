# Gittan for Claude

Ask Claude "what should I invoice?" and get an answer built on what you actually did.

[Gittan](https://gittan.sh) is a free program that reads the traces your work leaves
on your own computer, such as AI chats, editors, browser history and commits, and
suggests hours per customer. This plugin teaches Claude the way from suggested hours
to an invoice basis. It contains instructions only: no program, script or connection.

## Set up once

1. Install Gittan on a Mac or Linux computer. The way to do it is on [gittan.sh](https://gittan.sh).
2. Connect it to Claude. In a terminal, run `gittan mcp-setup claude-desktop` for the
   Claude desktop app, or `gittan mcp-setup claude-code` for Claude Code.
3. Quit Claude and open it again.

It needs Gittan 0.8.0 or newer, on the same computer as Claude. It does not work on the
web or on phones, because your hours are on your computer.

## What you can say

- "Close the week." Claude shows last week per customer, asks if it is right and saves your answer.
- "I also had a two hour meeting with Customer A on Tuesday." Claude adds it to your hours.
- "How many hours did Customer A get in November?"
- "What should I invoice?" Claude collects your approved hours as rows with date,
  description and hours. If your accounting tool is connected to Claude, it can put
  them in a draft there after you say yes.
- "Write the email to Customer A for November." You read it and send it yourself. If an
  email tool is connected to Claude and you ask for it, Claude can save it there as a draft.

## What is read, sent and saved

- The plugin itself reads and sends nothing. Gittan does, once you have connected it.
- Gittan's answers go to Claude: dates, hours, project names and customer names, names
  of AI chats, and titles of web pages if you ask to see them.
- Claude sends data to another service only if you have connected one and say yes: an
  invoice draft to your accounting tool, or an email draft to your email tool.
- Your approvals, corrections and added time are saved in Gittan's folder on your computer.
- Claude never sends an invoice or an email for you with this plugin.

More: [gittan.sh/privacy](https://gittan.sh/privacy/).

## License

GPL-3.0-or-later, like Gittan.
