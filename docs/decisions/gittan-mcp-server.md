# Gittan MCP server: session key, dependency and scope

Status: accepted
Date: 2026-12-24
Answers: M-0 in `docs/task-prompts/gittan-mcp-chat-to-invoice-task.md`

## 1. Can a tool call learn which chat it is in?

| Host | Answer | Evidence |
| --- | --- | --- |
| Claude Code | Yes. It sets `CLAUDE_CODE_SESSION_ID` for the servers it starts. | Checked with 2.1.357: a stdio server started by `claude -p` got the same id the session reported, although the parent shell had another one set. |
| Claude Desktop, Cursor and others | Not known to. Nothing in the protocol carries it. | The 2026-07-28 protocol removed its own sessions; a request names the client and version only. |

**Decision:** resolution 1 where the host offers it (`sessions: ["this_chat"]`), and
no guessing elsewhere. Resolution 2 (the newest chat in this folder) picks the
wrong chat when two run at once, and a wrong binding moves billable hours. The
person picks the chat from `gittan_pending_sessions` instead.

Not checked: whether the id follows when a session is resumed or cleared.

## 2. The official SDK, or our own?

**Decision:** our own, about 200 lines in `core/mcp_protocol.py`, no new dependency.

Over stdio the protocol is one JSON object per line and five methods. The Python
SDK (2.4.1) installs a web server, a crypto library and compiled wheels, in every
Gittan install or behind an extra that a non-developer has to know about.

The cost is following the protocol ourselves. Both generations are answered:
the `initialize` handshake (up to 2025-11-25) and the stateless 2026-07-28
version. The official client was used to check both by hand. If Gittan ever needs
more than tools, take the SDK instead of growing this file.

## 3. Hours: the web view's, not the terminal table's

A session counts whole for its lead project, as in the web view, because that is
what an approval there covers. Splitting it as `gittan report` does would show one
number in the chat and approve another.

## 4. "No network" means no new network

The spec said no tool makes a network request. Reading hours runs `gittan report`,
which asks GitHub when a username is set. Leaving GitHub out would make the chat
disagree with the web view about the same day. The rule is now: nothing beyond
what `gittan report` does, and never an accounting tool.

## 5. Rules are changed by chat, and previewed by running the report

Sorting rules are too hard to read for the person whose hours they sort, so the
assistant explains and changes them. The preview runs `gittan report` twice, with
and without the change, instead of estimating: rules interact (a web address, a
word and the lead project of a session), and an estimate that is wrong moves hours
between customers. A change can only be saved from a preview of the current rules.

The report carries which rules a web page matched (`rules` on an event), because
the address itself is left out of it.
