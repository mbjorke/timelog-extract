#!/usr/bin/env bash
# gittan — one-liner installer (https://gittan.sh)
#
# Canonical source lives in the Gittan app repo:
#   timelog-extract/packaging/install/gittan-install.sh
# `https://gittan.sh/install` mirrors this file via the gittan-home repo.
#
# Usage:
#   curl -fsSL https://gittan.sh/install | bash
#   curl -fsSL https://gittan.sh/install | bash -s -- --dry-run
#   curl -fsSL https://gittan.sh/install | bash -s -- --version 0.4.0
#   curl -fsSL https://gittan.sh/install | bash -s -- --no-fix-shadow
#   curl -fsSL https://gittan.sh/install | bash -s -- --help
#
# What it does:
#   - installs gittan with pipx when that and Python 3.10+ are there
#   - otherwise with uv, which brings its own Python, so a Mac with an old
#     Python or none at all works too; `pip install --user` is the last resort
#   - prints `gittan -V` to confirm
#   - by default uninstalls other timelog-extract copies that would shadow PATH
#     (Anaconda / old pip --user); use --no-fix-shadow to keep them
#
# The script does not read stdin, so piping from curl into bash is safe.
set -euo pipefail

PACKAGE="timelog-extract"   # PyPI package name
COMMAND="gittan"            # CLI command this puts on your PATH
PY_MIN_MAJOR=3
PY_MIN_MINOR=10
INSTALL_URL="https://gittan.sh/install"
UV_INSTALLER="https://github.com/astral-sh/uv/releases/latest/download/uv-installer.sh"
UV_HOME="$HOME/.local/share/gittan/uv"   # our own copy of uv, when the user has none
PY="python3"                             # Python for this script's own small checks

DRY_RUN=0
PIN_VERSION=""
FIX_SHADOW=1

print_help() {
  cat <<'EOF'
gittan installer — https://gittan.sh

Usage:
  curl -fsSL https://gittan.sh/install | bash
  curl -fsSL https://gittan.sh/install | bash -s -- --dry-run
  curl -fsSL https://gittan.sh/install | bash -s -- --version 0.4.0
  curl -fsSL https://gittan.sh/install | bash -s -- --no-fix-shadow

Options:
  --dry-run            Print what would happen; make no changes.
  --version VERSION    Install a specific PyPI version, e.g. 0.4.0.
  --fix-shadow        Default: uninstall other timelog-extract copies that
                       shadow the fresh binary on PATH (Anaconda / old pip).
  --no-fix-shadow     Keep other installs; only warn if PATH still shadows.
  --help, -h           Show this help and exit.

Do not use plain `pip install -U timelog-extract` on an old Python: pip will
silently install the newest release that Python still supports (e.g. 0.3.0 on
3.9) instead of current. Prefer this installer or pipx on Python 3.10+.

The script does not read stdin, so piping from curl into bash is safe.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --fix-shadow) FIX_SHADOW=1; shift ;;
    --no-fix-shadow) FIX_SHADOW=0; shift ;;
    --version)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* || ! "$2" =~ ^[0-9] ]]; then
        printf '\033[1;31m !!\033[0m --version needs a version like 0.4.0, got: %s\n' "${2:-<none>}" >&2
        exit 2
      fi
      PIN_VERSION="$2"
      shift 2
      ;;
    --help|-h) print_help; exit 0 ;;
    *) echo "Unknown option: $1" >&2; echo "Run with --help for usage." >&2; exit 2 ;;
  esac
done

note() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m !!\033[0m %s\n' "$*" >&2; exit 1; }

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '   (dry-run) %s\n' "$*"
  else
    "$@"
  fi
}

same_path() {
  "$PY" -c 'import os,sys; print("yes" if os.path.realpath(sys.argv[1])==os.path.realpath(sys.argv[2]) else "no")' "$1" "$2" 2>/dev/null || echo no
}

# List every gittan on PATH (first wins for a plain `gittan` invocation).
list_command_on_path() {
  local name="$1"
  local -a seen=()
  local dir candidate real already s
  local old_ifs="$IFS"
  IFS=':'
  # shellcheck disable=SC2086
  for dir in $PATH; do
    IFS="$old_ifs"
    [[ -z "$dir" ]] && continue
    candidate="${dir%/}/${name}"
    [[ -x "$candidate" || -f "$candidate" ]] || continue
    real="$("$PY" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$candidate" 2>/dev/null || echo "$candidate")"
    already=0
    for s in "${seen[@]+"${seen[@]}"}"; do
      if [[ "$s" == "$real" ]]; then already=1; break; fi
    done
    [[ "$already" -eq 1 ]] && continue
    seen+=("$real")
    printf '%s\n' "$candidate"
  done
  IFS="$old_ifs"
}

# Best-effort: uninstall timelog-extract via the Python that owns a console script.
owner_python_for_script() {
  local bin="$1"
  local shebang first rest sibling
  shebang="$(head -n 1 "$bin" 2>/dev/null || true)"
  if [[ "$shebang" == "#!"* ]]; then
    first="${shebang:2}"
    first="${first%%[[:space:]]*}"
    rest="${shebang#*[[:space:]]}"
    if [[ "$(basename "$first")" == "env" && "$rest" != "$shebang" ]]; then
      printf '%s\n' "${rest%%[[:space:]]*}"
      return 0
    fi
    if [[ -x "$first" ]]; then
      printf '%s\n' "$first"
      return 0
    fi
  fi
  sibling="$(dirname "$bin")/python"
  if [[ -x "$sibling" ]]; then
    printf '%s\n' "$sibling"
    return 0
  fi
  sibling="$(dirname "$bin")/python3"
  if [[ -x "$sibling" ]]; then
    printf '%s\n' "$sibling"
    return 0
  fi
  return 1
}

uninstall_via_script() {
  local bin="$1"
  local owner
  if ! owner="$(owner_python_for_script "$bin")"; then
    warn "Could not find Python that owns ${bin}; skip uninstall."
    return 1
  fi
  note "Uninstalling ${PACKAGE} via ${owner} (was shadowing at ${bin})"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '   (dry-run) %s -m pip uninstall -y %s\n' "$owner" "$PACKAGE"
    return 0
  fi
  "$owner" -m pip uninstall -y "$PACKAGE" 2>/dev/null || {
    warn "pip uninstall via ${owner} failed — remove ${bin} manually if it still shadows."
    return 1
  }
}

# --- Python ---
# On a Mac without Apple's developer tools, /usr/bin/python3 is a stand-in that
# only opens a window offering to install them. Don't touch it.
python_is_stand_in() {
  [[ "$(uname -s)" == "Darwin" && "$(command -v python3)" == "/usr/bin/python3" ]] && ! xcode-select -p >/dev/null 2>&1
}
PY_VERSION_OUTPUT=""
PY_OK=0
if command -v python3 >/dev/null 2>&1 && ! python_is_stand_in; then
  PY_VERSION_OUTPUT="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
fi
if [[ -n "$PY_VERSION_OUTPUT" ]]; then
  PY_MAJOR="${PY_VERSION_OUTPUT%%.*}"
  PY_MINOR="${PY_VERSION_OUTPUT##*.}"
  if [[ "$PY_MAJOR" -gt "$PY_MIN_MAJOR" ]] || { [[ "$PY_MAJOR" -eq "$PY_MIN_MAJOR" ]] && [[ "$PY_MINOR" -ge "$PY_MIN_MINOR" ]]; }; then
    PY_OK=1
    note "Found Python ${PY_VERSION_OUTPUT}"
  fi
fi

# uv: the user's own, or a private copy that leaves their shell setup alone.
UV_BIN=""
find_or_get_uv() {
  local script
  if command -v uv >/dev/null 2>&1; then UV_BIN="$(command -v uv)"; return 0; fi
  if [[ -x "$UV_HOME/uv" ]]; then UV_BIN="$UV_HOME/uv"; return 0; fi
  note "Fetching uv, a small installer that brings its own Python: ${UV_INSTALLER}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '   (dry-run) download uv to %s\n' "$UV_HOME"
    UV_BIN="$UV_HOME/uv"
    return 0
  fi
  script="$(mktemp)"
  if curl -fsSL "$UV_INSTALLER" -o "$script" && UV_UNMANAGED_INSTALL="$UV_HOME" sh "$script" >/dev/null 2>&1 && [[ -x "$UV_HOME/uv" ]]; then
    UV_BIN="$UV_HOME/uv"
  fi
  rm -f "$script"
  [[ -n "$UV_BIN" ]]
}

# --- install spec ---
INSTALL_SPEC="${PACKAGE}"
if [[ -n "$PIN_VERSION" ]]; then
  INSTALL_SPEC="${PACKAGE}==${PIN_VERSION}"
  note "Requested version: ${PIN_VERSION}"
fi

# --- existing install? (re-running the installer is a supported upgrade path) ---
EXISTING_BIN="$(command -v "$COMMAND" 2>/dev/null || true)"
EXISTING_VERSION=""
if [[ -n "$EXISTING_BIN" ]]; then
  EXISTING_VERSION="$("$EXISTING_BIN" -V 2>/dev/null | awk '{print $NF}' || true)"
  note "Found existing ${COMMAND}${EXISTING_VERSION:+ ${EXISTING_VERSION}} at ${EXISTING_BIN} — upgrading (reinstall)."
fi

# --- pipx preferred ---
PIPX_CMD=()
if [[ "$PY_OK" -eq 0 ]]; then
  :  # pipx would use the Python that is missing or too old
elif command -v pipx >/dev/null 2>&1; then
  PIPX_CMD=(pipx)
elif python3 -m pipx --version >/dev/null 2>&1; then
  PIPX_CMD=(python3 -m pipx)
fi

if [[ "${#PIPX_CMD[@]}" -gt 0 ]]; then
  note "Installing ${COMMAND} with pipx: ${PIPX_CMD[*]} install --force ${INSTALL_SPEC}"
  run "${PIPX_CMD[@]}" install --force "$INSTALL_SPEC"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    "${PIPX_CMD[@]}" ensurepath || true
  fi
elif find_or_get_uv; then
  note "Installing ${COMMAND} with uv (usually a few seconds)"
  # --managed-python: uv's own Python, so a later system or Homebrew upgrade can't break Gittan.
  run "$UV_BIN" tool install --quiet --force --managed-python "$INSTALL_SPEC" || die "uv could not install ${INSTALL_SPEC}; see the message above."
  if [[ "$DRY_RUN" -eq 0 ]]; then
    "$UV_BIN" tool update-shell >/dev/null 2>&1 || true
    [[ "$PY_OK" -eq 1 ]] || PY="$("$UV_BIN" tool dir)/${PACKAGE}/bin/python"
  fi
elif [[ "$PY_OK" -eq 0 ]]; then
  die "Could not download uv, and Python ${PY_MIN_MAJOR}.${PY_MIN_MINOR}+ was not found${PY_VERSION_OUTPUT:+ (found ${PY_VERSION_OUTPUT})}.
Check the connection and run this again, or install Python first: https://www.python.org/downloads/"
else
  warn "Neither pipx nor uv could be used; falling back to 'pip install --user'."
  warn "For an isolated install with reliable PATH, install pipx: https://pypa.github.io/pipx/"
  if ! python3 -m pip --version >/dev/null 2>&1; then
    die "pip is unavailable for Python ${PY_VERSION_OUTPUT}. Install pip and retry, or use pipx."
  fi
  note "Installing ${COMMAND} with pip --user: python3 -m pip install --user --upgrade ${INSTALL_SPEC}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '   (dry-run) %s\n' "python3 -m pip install --user --upgrade $INSTALL_SPEC"
  else
    pip_out="$(python3 -m pip install --user --upgrade "$INSTALL_SPEC" 2>&1)" || {
      if printf '%s\n' "$pip_out" | grep -qi 'externally-managed-environment'; then
        die "pip refused to install: this Python is externally managed (PEP 668).
This is common on Debian/Ubuntu and Homebrew Python. Choose one:
  pipx (recommended):  https://pypa.github.io/pipx/
  virtualenv:          python3 -m venv .venv && source .venv/bin/activate && pip install ${INSTALL_SPEC}
  opt in explicitly:   python3 -m pip install --user --upgrade --break-system-packages ${INSTALL_SPEC}"
      fi
      printf '%s\n' "$pip_out" >&2
      die "pip install failed; see pip output above."
    }
  fi
fi

# --- confirm ---
note "Installed ${COMMAND}. Checking version…"

# Check the binary this run installed — not whatever PATH resolves first. An
# older install earlier in PATH otherwise answers here and reports a stale
# version right after a successful upgrade (gittan-home#8).
INSTALLED_BIN=""
if [[ "${#PIPX_CMD[@]}" -gt 0 ]]; then
  pipx_bin_dir="$("${PIPX_CMD[@]}" environment --value PIPX_BIN_DIR 2>/dev/null || true)"
  INSTALLED_BIN="${pipx_bin_dir:-${PIPX_BIN_DIR:-$HOME/.local/bin}}/${COMMAND}"
elif [[ -n "$UV_BIN" ]]; then
  INSTALLED_BIN="$("$UV_BIN" tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")/${COMMAND}"
else
  user_base="$(python3 -m site --user-base 2>/dev/null || true)"
  [[ -n "$user_base" ]] && INSTALLED_BIN="${user_base}/bin/${COMMAND}"
fi
# uv can answer with a path like ~/.local/share/../bin; show the plain one.
if [[ -x "$INSTALLED_BIN" ]]; then
  INSTALLED_BIN="$(cd "$(dirname "$INSTALLED_BIN")" && pwd)/${COMMAND}"
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf '   (dry-run) %s\n' "${INSTALLED_BIN:-$COMMAND} -V"
  if [[ "$FIX_SHADOW" -eq 1 ]]; then
    printf '   (dry-run) would uninstall PATH shadows of %s\n' "$COMMAND"
  fi
elif [[ -n "$INSTALLED_BIN" && -x "$INSTALLED_BIN" ]]; then
  "$INSTALLED_BIN" -V || warn "${COMMAND} -V did not succeed."
  NEW_VERSION="$("$INSTALLED_BIN" -V 2>/dev/null | awk '{print $NF}' || true)"
  if [[ -n "$EXISTING_VERSION" && -n "$NEW_VERSION" ]]; then
    if [[ "$EXISTING_VERSION" != "$NEW_VERSION" ]]; then
      note "Upgraded ${COMMAND} ${EXISTING_VERSION} → ${NEW_VERSION}"
    else
      note "Reinstalled ${COMMAND} (already at ${NEW_VERSION})."
    fi
  fi

  # Optional: remove other timelog-extract installs that win on PATH.
  if [[ "$FIX_SHADOW" -eq 1 ]]; then
    while IFS= read -r other; do
      [[ -z "$other" ]] && continue
      if [[ "$(same_path "$other" "$INSTALLED_BIN")" == "yes" ]]; then
        continue
      fi
      uninstall_via_script "$other" || true
    done < <(list_command_on_path "$COMMAND")
    hash -r 2>/dev/null || true
  fi

  RESOLVED="$(command -v "$COMMAND" 2>/dev/null || true)"
  SAME="no"
  if [[ -n "$RESOLVED" ]]; then
    SAME="$(same_path "$RESOLVED" "$INSTALLED_BIN")"
  fi
  if [[ -n "$RESOLVED" && "$SAME" != "yes" ]]; then
    OLD_VER="$("$RESOLVED" -V 2>/dev/null | awk '{print $NF}' || true)"
    warn "Your shell resolves '${COMMAND}' to ${RESOLVED}${OLD_VER:+ (${OLD_VER})} — that OLDER install shadows the one just installed (${INSTALLED_BIN}${NEW_VERSION:+ (${NEW_VERSION})})."
    if [[ "$FIX_SHADOW" -eq 0 ]]; then
      warn "Re-run without --no-fix-shadow (default cleans this up), or manually:"
    else
      warn "Automatic cleanup did not clear PATH. Manually:"
    fi
    warn "  $(dirname "$RESOLVED")/python -m pip uninstall -y ${PACKAGE}   # if that python exists"
    warn "Then:  hash -r && ${COMMAND} -V"
    # --no-fix-shadow is documented as warn-only: the user asked us to leave the
    # competing install alone, so a shadowed PATH is the outcome they chose, not
    # a failed install. Exiting non-zero there would break scripted opt-outs.
    # The default path did try to clear the shadow, so still finding one means
    # the cleanup did not work and that is a real error.
    if [[ "$FIX_SHADOW" -eq 1 ]]; then
      die "Install succeeded, but PATH still shadows the new ${COMMAND}."
    fi
  fi
elif command -v "$COMMAND" >/dev/null 2>&1; then
  "$COMMAND" -V || warn "${COMMAND} -V did not succeed."
else
  warn "${COMMAND} is not on PATH in this shell yet."
  warn "Open a new terminal (or run 'pipx ensurepath' and restart your shell), then: ${COMMAND} -V"
fi
echo
if [[ "$DRY_RUN" -eq 0 && -n "$INSTALLED_BIN" && -x "$INSTALLED_BIN" ]] && ! command -v "$COMMAND" >/dev/null 2>&1; then
  # This shell started before the install, so the plain command is not found here yet.
  note "Start Gittan now:  $(printf '%q' "$INSTALLED_BIN") serve"
  note "In a new terminal window it is just:  ${COMMAND} serve"
else
  note "Start Gittan:  ${COMMAND} serve"
fi
note "It opens in your browser and shows the week it found. Everything stays on this computer."
note "Help: https://gittan.sh"
