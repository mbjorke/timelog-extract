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
#   - "shadow_log" must be on in that repo's timelog_projects.json (checked here,
#     and again by capture --if-enabled)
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

# Consent first, independently of gittan: "shadow_log": "on" in the projects
# config. Stricter than gittan, which keeps the log on this computer unless told
# not to: this hook pushes it to a remote, so a missing key is off here. Checked before any capture, pull or push, so an opt-out stops
# publication even when capture itself fails before reaching its own check.
# Like gittan: GITTAN_PROJECTS_CONFIG is stripped and "~" expanded, and a blank
# value falls back to the data repo's config.
if ! python3 -c 'import json,os,sys
path = sys.argv[1].strip() or os.path.join(sys.argv[2], "timelog_projects.json")
try:
    d = json.load(open(os.path.expanduser(path), encoding="utf-8"))
except Exception:
    sys.exit(1)
sys.exit(0 if isinstance(d, dict) and str(d.get("shadow_log", "off")).strip().lower() == "on" else 1)' "${GITTAN_PROJECTS_CONFIG:-}" "$DATA_DIR" 2>/dev/null; then
  exit 0
fi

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

# Hook setups don't always export the session id, but the payload always has it.
payload_session="$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
session="${CLAUDE_CODE_REMOTE_SESSION_ID:-${payload_session:-${CLAUDE_CODE_SESSION_ID:-unknown}}}"
session="$(printf '%s' "$session" | tr -cd 'A-Za-z0-9_-')"
session="$(printf '%s' "${session: -12}" | sed 's/^[-_]*//')"
device="${GITTAN_DEVICE:-claude-cloud-${session:-unknown}}"

GITTAN_CMD="${GITTAN_BIN:-$(command -v gittan 2>/dev/null || true)}"
if [ -z "$GITTAN_CMD" ] || [ ! -x "$GITTAN_CMD" ]; then
  log "gittan not found; install timelog-extract in the environment setup script"
  exit 0
fi

capture_ok=1
if ! out="$(GITTAN_HOME="$DATA_DIR" "$GITTAN_CMD" capture --if-enabled --device "$device" 2>&1)"; then
  # Don't commit a half-written capture, but still upload commits that earlier
  # runs could not push: they vanish with the container otherwise.
  capture_ok=0
  log "capture failed; uploading any pending commits"
  printf '%s\n' "$out" >&2
fi

# shadow_log off means the operator opted out: publish nothing, not even
# commits a previous run left unpushed.
case "$out" in
  *"Capture skipped"*) exit 0 ;;
esac

cd "$DATA_DIR" || exit 0

# Only the evidence store is ours to commit. Anything else in the data repo
# (config, including the edit that turns shadow_log off) is left alone.
if [ "$capture_ok" = "1" ] && [ -n "$(git status --porcelain -- evidence 2>/dev/null)" ]; then
  git add -A -- evidence 2>/dev/null || { log "git add failed"; exit 0; }
  if ! out="$(git commit -q -m "capture: $device ($(date '+%Y-%m-%d %H:%M'))" -- evidence 2>&1)"; then
    log "commit failed"; printf '%s\n' "$out" >&2; exit 0
  fi
fi

# Push whenever this clone is ahead — including commits a previous run made but
# failed to push. Returning early on a clean tree would strand them, and they
# vanish with the container.
ahead="$(git rev-list --count '@{u}..HEAD' 2>/dev/null || echo 1)"
[ "$ahead" = "0" ] && exit 0

# Other sessions push to the same repo; their files differ, so a rebase is clean.
# --autostash keeps local edits outside evidence/ (never committed here) from
# blocking the rebase.
if ! out="$(git pull --rebase --autostash -q 2>&1)"; then
  git rebase --abort >/dev/null 2>&1 || true
  log "pull failed, commit kept locally (lost when the container is reclaimed)"
  printf '%s\n' "$out" >&2
  exit 0
fi
# A local edit that overlaps an upstream change comes back from the autostash
# with conflict markers, and git still exits 0. A config full of markers reads
# as "shadow_log off" and silently stops capture. Resolve to the LOCAL edit, never
# to upstream: the local edit may be an opt-out ("shadow_log": "off") that must
# not be undone by a pull. The upstream change stays in HEAD, visible as a diff.
conflicted="$(git diff --name-only --diff-filter=U 2>/dev/null)"
if [ -n "$conflicted" ]; then
  printf '%s\n' "$conflicted" | while IFS= read -r f; do
    # Stage 3 is the stashed (local) side. Without it the local edit was a
    # deletion. Clear the conflict only once the file holds the local result.
    if ! stages="$(git ls-files -u -- "$f" 2>/dev/null)"; then
      log "could not read conflict stages for $f; left untouched"
    elif printf '%s\n' "$stages" | awk '$3 == 3 { found = 1 } END { exit !found }'; then
      git checkout -q --theirs -- "$f" 2>/dev/null && git reset -q -- "$f" 2>/dev/null \
        || log "could not resolve $f to the local version; left in conflict"
    else
      rm -f -- "$f" && [ ! -e "$f" ] && git reset -q -- "$f" 2>/dev/null \
        || log "could not keep the local deletion of $f; left in conflict"
    fi
  done
  log "local edits conflicted with upstream; kept the local version (also in git stash): $(printf '%s' "$conflicted" | tr '\n' ' ')"
fi
if ! out="$(git push -q 2>&1)"; then
  log "push failed, commit kept locally (lost when the container is reclaimed)"
  printf '%s\n' "$out" >&2
fi
exit 0
