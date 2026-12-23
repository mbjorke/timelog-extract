#!/usr/bin/env bash
# Auto-commit the local gittan data dir so config, observed/reported caches, the
# invoice ledger, and worklogs are always versioned — and can never be lost
# unrecoverably again (incident docs/incidents/2026-07-01-observed-cache-overwrite-degrades-closed-months.md).
#
# Meant to run on a short timer (launchd / cron) — see
# docs/runbooks/gittan-data-autocommit.md. Best-effort and non-fatal: if a
# concurrent git op holds index.lock, add/commit fails and we retry next tick.
# Committed files survive any `git clean` a concurrent tool may run.
#
# Captures first, then commits: preserving an empty dir is not durability. The
# capture step is gated on "shadow_log": "on" (via --if-enabled), so a timer never
# starts writing evidence the operator did not turn on.
#
#   GITTAN_HOME                 data dir (default: ~/.gittan)
#   GITTAN_AUTOCOMMIT_PUSH=1    also sync with the (private) remote — off by default;
#                               commit-only keeps everything local. Sync means
#                               pull --rebase first (other devices and the cloud
#                               session sync write their own files there), then push.
#   GITTAN_AUTOCOMMIT_CAPTURE=0 skip the capture step (commit-only, previous behavior)
#   GITTAN_BIN                  gittan executable (default: first on PATH)
set -uo pipefail

DATA_DIR="${GITTAN_HOME:-$HOME/.gittan}"

# Capture this device's session evidence before committing. Best-effort: a
# missing binary or a failed capture must never block the commit that follows,
# and --if-enabled makes it a no-op unless the operator enabled the shadow log.
if [ "${GITTAN_AUTOCOMMIT_CAPTURE:-1}" = "1" ]; then
  GITTAN_CMD="${GITTAN_BIN:-$(command -v gittan 2>/dev/null || true)}"
  if [ -n "$GITTAN_CMD" ] && [ -x "$GITTAN_CMD" ]; then
    # Same data dir capture + commit: evidence_base_dir honours GITTAN_HOME.
    # Same silence rule as the push below: never block the commit, always say
    # so. A capture that fails every run is evidence quietly not being kept.
    if ! capture_output="$(GITTAN_HOME="$DATA_DIR" "$GITTAN_CMD" capture --if-enabled 2>&1)"; then
      printf '%s autocommit: capture failed, continuing to commit\n%s\n' \
        "$(date '+%Y-%m-%d %H:%M')" "$capture_output" >&2
    fi
  fi
fi

cd "$DATA_DIR" 2>/dev/null || exit 0
[ -d .git ] || exit 0

# Keys never go into the history: a private remote is still a copy of the key
# that nobody remembers when it leaks. Only this clone's own exclude file is
# touched, never the person's .gitignore.
KEY_FILES="nocfo.json integrations.json github.json lovable.json serve-token open-hive.html"
exclude_file="$(git rev-parse --git-path info/exclude)"
mkdir -p "$(dirname "$exclude_file")"
for name in $KEY_FILES; do
  # The second pattern is the store's temporary file while it is being written.
  for pattern in "/$name" "/.${name%.*}[-.]*"; do
    grep -qxF -- "$pattern" "$exclude_file" 2>/dev/null || printf '%s\n' "$pattern" >>"$exclude_file"
  done
done

# A commit that stops tracking a key also deletes the file wherever it is
# replayed, this clone included when a pull rebases. So the keys are set aside
# during the pull and put back if git took them.
keys_aside=""
set_keys_aside() {
  keys_aside="$(mktemp -d)" || return 1
  trap 'rm -rf "$keys_aside"' EXIT
  for name in $KEY_FILES; do
    if [ -f "$name" ] && [ ! -L "$name" ]; then cp -p "$name" "$keys_aside/$name" || return 1; fi
  done
}
put_keys_back() {
  for name in $KEY_FILES; do
    if [ -f "$keys_aside/$name" ] && ! cmp -s "$keys_aside/$name" "$name"; then
      cp -p "$keys_aside/$name" "$name"
    fi
  done
}

if [ "${GITTAN_AUTOCOMMIT_PUSH:-0}" = "1" ] && git rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
  # Pull before anything else, even when nothing changed here: phone and web
  # sessions arrive as files the cloud sync pushed (cloud-sessions/), and a
  # remote this clone has not pulled also makes the push below fail as a
  # non-fast-forward. Other writers only add their own files, so the rebase has
  # nothing to merge; if it still fails, put the clone back and say so.
  if ! set_keys_aside; then
    printf '%s autocommit: could not set the keys aside, skipping pull and push\n' "$(date '+%Y-%m-%d %H:%M')" >&2
    GITTAN_AUTOCOMMIT_PUSH=0
  elif ! pull_output="$(git pull --rebase --autostash -q 2>&1)"; then
    git rebase --abort >/dev/null 2>&1 || true
    printf '%s autocommit: pull failed, continuing with local data\n%s\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$pull_output" >&2
  fi
  [ -z "$keys_aside" ] || put_keys_back
fi

for name in $KEY_FILES; do
  if git ls-files --error-unmatch -- "$name" >/dev/null 2>&1; then
    git rm -q --cached -- "$name" 2>/dev/null || exit 0
    printf '%s autocommit: %s holds a key and is no longer committed. Older commits still have it: make a new key.\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$name" >&2
  fi
done

# Nothing changed → nothing to do (keeps the log quiet).
[ -n "$(git status --porcelain 2>/dev/null)" ] || exit 0

git add -A 2>/dev/null || exit 0
git commit -q -m "auto: $(date '+%Y-%m-%d %H:%M')" 2>/dev/null || exit 0

if [ "${GITTAN_AUTOCOMMIT_PUSH:-0}" = "1" ]; then
  # Best-effort backup to a PRIVATE remote: a failed push must never undo or
  # block the commit, which is the durable part. But it must not be *silent*.
  # `-q 2>/dev/null || true` reported success by saying nothing, so a diverged
  # history failed here every ten minutes from June to August and left no trace
  # anywhere — the operator believed their evidence was backed up when the last
  # push that reached the remote was two months old.
  if ! push_output="$(git push 2>&1)"; then
    printf '%s autocommit: push failed, commit is safe locally\n%s\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$push_output" >&2
  fi
fi
