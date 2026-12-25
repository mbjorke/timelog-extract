# Slack source

Gittan can count messages **you sent** in Slack as communication context
(`passive_context`). It never stores message text.

## Setup

1. Create a Slack user token with the **`search:read`** scope (user tokens
   start with `xoxp-`). Bot tokens cannot search your messages.
2. Make the token available in one of these ways (first match wins):
   - `SLACK_USER_TOKEN`
   - `SLACK_API_TOKEN`
   - hive Inställningar → Slack, saved in `~/.gittan/integrations.json`
3. Run `gittan doctor` and confirm the **Slack Source** row says the token is
   present. The row never prints the token.
4. Run a report, for example `gittan report --today --source-summary`.

`--slack-source auto` (default) collects Slack only when a token is present.
`--slack-source off` skips Slack entirely. `--slack-source on` still needs a
token and reports clearly when it is missing.

## What is collected

- Timestamp of each message you sent in the report window
- Channel name, or a generic "direct message" / "group message" label
- Workspace name when Slack returns it

Direct-message counterpart names, message bodies, files, and reactions are
dropped.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| Doctor: not configured | Set `SLACK_USER_TOKEN` or save the token in hive. |
| Doctor: Slack desktop found, no token | The desktop app alone is not enough; add a user token. |
| `collector_status` failed | Check the token, `search:read` scope, and network; re-run `gittan doctor`. |
| Zero events | Confirm you sent messages in that date window; Slack search can lag a few minutes. |

Related: [`../specs/slack-source.md`](../specs/slack-source.md),
[`../specs/source-collector-contract.md`](../specs/source-collector-contract.md).
