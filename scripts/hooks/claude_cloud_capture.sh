#!/usr/bin/env bash
# Claude Code hook: capture a CLOUD session's evidence before the container is
# reclaimed, and push it to the operator's private gittan data repo.
#
# Wire it to the Stop and SessionEnd hook events (see
# docs/runbooks/device-session-capture.md → "Automatic capture in cloud
# sessions"). Stop fires after every turn, so a session that is simply
# abandoned — and later reclaimed — is still captured; SessionEnd covers a
# clean exit. Capture is idempotent, so running often is safe.
#
# Opt-in at every level, and a no-op anywhere it was not asked for:
#   - only runs in a Claude Code cloud session (CLAUDE_CODE_REMOTE=true)
#   - only when GITTAN_HOME points at a git clone of the private data repo
#   - capture runs with --if-enabled, so "shadow_log" must be on in that config
#
# Every container has the same host name, so the device label is derived from
# the session id ("claude-cloud-<id>"). Distinct labels mean distinct month
# files, so concurrent sessions never edit the same file and the pull --rebase
# before the push has nothing to merge.
#
# A hook must never break the session: it always exits 0, and every failure is
# reported on stderr rather than swallowed.
#
#   GITTAN_HOME                       clone of the private data repo (required)
#   GITTAN_DEVICE                     device label override
#   GITTAN_BIN                        gittan executable (default: first on PATH)
#   GITTAN_CLOUD_CAPTURE_MIN_SECONDS  skip a Stop run this soon after the last
#                                     one (default 300); SessionEnd always runs
set -uo pipefail

log() { printf '%s cloud-capture: %s\n' "$(date '+%Y-%m-%d %H:%M')" "$*" >&2; }

[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0

DATA_DIR="${GITTAN_HOME:-}"
[ -n "$DATA_DIR" ] && [ -d "$DATA_DIR/.git" ] || exit 0

# The hook payload arrives on stdin as JSON; only the event name matters here.
payload="$(cat 2>/dev/null || true)"
event="Stop"
if printf '%s' "$payload" | grep -q '"hook_event_name"[[:space:]]*:[[:space:]]*"SessionEnd"'; then
  event="SessionEnd"
fi

stamp="$DATA_DIR/.git/gittan-cloud-capture.stamp"
min_seconds="${GITTAN_CLOUD_CAPTURE_MIN_SECONDS:-300}"
if [ "$event" = "Stop" ] && [ -f "$stamp" ]; then
  last="$(cat "$stamp" 2>/dev/null || echo 0)"
  now="$(date +%s)"
  case "$last" in ''|*[!0-9]*) last=0 ;; esac
  [ $((now - last)) -lt "$min_seconds" ] && exit 0
fi
date +%s > "$stamp" 2>/dev/null || true

session="${CLAUDE_CODE_REMOTE_SESSION_ID:-${CLAUDE_CODE_SESSION_ID:-unknown}}"
session="$(printf '%s' "$session" | tr -cd 'A-Za-z0-9_-')"
session="${session: -12}"
device="${GITTAN_DEVICE:-claude-cloud-${session:-unknown}}"

GITTAN_CMD="${GITTAN_BIN:-$(command -v gittan 2>/dev/null || true)}"
if [ -z "$GITTAN_CMD" ] || [ ! -x "$GITTAN_CMD" ]; then
  log "gittan not found; install timelog-extract in the environment setup script"
  exit 0
fi

if ! out="$(GITTAN_HOME="$DATA_DIR" "$GITTAN_CMD" capture --if-enabled --device "$device" 2>&1)"; then
  log "capture failed"
  printf '%s\n' "$out" >&2
  exit 0
fi

cd "$DATA_DIR" || exit 0
[ -n "$(git status --porcelain 2>/dev/null)" ] || exit 0

git add -A 2>/dev/null || { log "git add failed"; exit 0; }
if ! out="$(git commit -q -m "capture: $device ($(date '+%Y-%m-%d %H:%M'))" 2>&1)"; then
  log "commit failed"; printf '%s\n' "$out" >&2; exit 0
fi

# Other sessions push to the same repo; their files differ, so a rebase is clean.
if ! out="$(git pull --rebase -q 2>&1)"; then
  git rebase --abort >/dev/null 2>&1 || true
  log "pull failed, commit kept locally (lost when the container is reclaimed)"
  printf '%s\n' "$out" >&2
  exit 0
fi
if ! out="$(git push -q 2>&1)"; then
  log "push failed, commit kept locally (lost when the container is reclaimed)"
  printf '%s\n' "$out" >&2
fi
exit 0
