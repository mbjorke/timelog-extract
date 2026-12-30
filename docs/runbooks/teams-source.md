# Microsoft Teams source

Gittan can read Microsoft Teams as supporting context: timestamps plus
team/channel/meeting titles. It does not read chat or channel message bodies.

## What is collected

- Local Chromium/WebView **History** inside classic Teams and new Teams v2
  data folders (macOS and Linux).
- Optional Microsoft Graph metadata when `TEAMS_ACCESS_TOKEN` or
  `MICROSOFT_GRAPH_TOKEN` is set: chat topics and Teams meeting subjects. Other
  Outlook appointments and declined meetings are skipped, and a meeting marked
  private shows as "Teams meeting".

IndexedDB conversation caches are not opened.

## Local paths

| Client | Typical root |
| --- | --- |
| Classic Teams (macOS) | `~/Library/Application Support/Microsoft/Teams` |
| New Teams v2 (macOS) | `~/Library/Containers/com.microsoft.teams2/Data/Library/Application Support/Microsoft/MSTeams` |
| New Teams group container | `~/Library/Group Containers/UBF8T346G9.com.microsoft.teams` |
| Classic Teams (Linux) | `~/.config/Microsoft/Microsoft Teams` |
| New Teams / community Linux | `~/.config/Microsoft/MSTeams`, `~/.config/teams-for-linux` |

The two container folders are read only with `--teams-source on`. macOS asks
before one app may read another app's data, and the read waits until someone
answers. A report in `auto`, or `gittan serve` in the background, must not stop
there, so `auto` never touches them. With Full Disk Access for the app that
runs `gittan`, macOS should not ask.

## Flags and token

- `--teams-source auto|on|off` (default `auto`)
- Graph token: `TEAMS_ACCESS_TOKEN` or `MICROSOFT_GRAPH_TOKEN`
- Least-privilege Graph scopes: `Chat.ReadBasic`, `Calendars.ReadBasic` (or
  `Calendars.Read`). Do not grant message-read scopes for this source.

`gittan doctor` shows a **Microsoft Teams** local row and a **Teams Source**
token/mode row. The token value is never printed. The local row names the last
visit; after a month without one it is no longer green, since Teams may have
stopped writing History.

## Evidence role

Teams is `passive_context`. Meeting rows are scheduled context and do not
create worked hours by themselves. See
`docs/specs/source-evidence-policy.md` and
`docs/task-prompts/teams-source-task.md`.
