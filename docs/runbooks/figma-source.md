# Figma source setup

Gittan can count Figma design work from the local desktop app and, optionally,
from the Figma REST API.

## Local desktop (no token)

Install and open Figma Desktop so it writes `settings.json`:

- macOS: `~/Library/Application Support/Figma/settings.json`
- Linux: `~/.config/Figma/settings.json` or `~/.config/figma-linux/settings.json`

Then run `gittan doctor` and confirm the **Figma** row is readable.

Local collection only emits events when a recent-file entry has a timestamp
inside the report window. Open tabs without timestamps are used as file keys
when a token is also present.

## Optional API token

1. In Figma: account menu → Settings → Security → Personal access tokens.
2. Create a token with read scopes for current user, file versions, and
   (if you use a team id) projects/files.
3. Export it in the shell that runs Gittan:

```bash
export FIGMA_TOKEN=...          # never commit this
export FIGMA_FILE_KEYS=abc123   # optional, comma-separated file keys
export FIGMA_TEAM_ID=...        # optional, lists team project files
```

`--figma-source auto` (default) turns the source on when Desktop settings or
`FIGMA_TOKEN` is present. Use `--figma-source off` to skip Figma entirely.

## Privacy

Gittan reads file titles, keys, and timestamps. It does not read design
document contents, comments, cookies, or desktop login tokens. Doctor never
prints `FIGMA_TOKEN`.

Details: [`../sources/figma.md`](../sources/figma.md).
