"""`gittan doctor --json`: the health table as data, for the Gittan web view.

The doctor table is built once (``core/cli_doctor_sources_projects.py``); this
module turns its rows into plain dicts and adds a short, plain-language fix for
the problems a person can fix themselves. Each fix has a stable ``key`` so the
web view can show its own translation, and English ``text`` as the fallback.

Everything stays on this machine: the payload is printed to stdout, and
``gittan serve`` hands it only to pages on this machine (``/__gittan/doctor``).
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from rich.table import Table
from rich.text import Text

from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, WARN_ICON

DOCTOR_JSON_VERSION = "1"

_STATUS_BY_ICON = {OK_ICON: "ok", WARN_ICON: "warn", FAIL_ICON: "fail", NA_ICON: "na"}

FULL_DISK_ACCESS = (
    "Give the app that runs gittan (Terminal, your editor or the Claude app) Full Disk Access in "
    "System Settings > Privacy & Security > Full Disk Access, then restart `gittan serve`."
)

# (key, English text) per fix. The web view looks up ``key`` for its own wording.
FIXES: dict[str, str] = {
    "full_disk_access": FULL_DISK_ACCESS,
    "read_permission": "Your user may not read this file. Check who owns it and its permissions, then try again.",
    "close_app": "The app holds its database open. Close it for a moment and check again.",
    "run_setup": "Run `gittan setup` once to create your project config.",
    "worklog_missing": "Create the worklog file, or set `worklog` paths in timelog_projects.json.",
    "cli_path": "Run `pipx ensurepath`, open a new terminal, then run `gittan doctor` again.",
    "shadow_log": 'Add "shadow_log": "on" to timelog_projects.json so Gittan keeps its own copy of the evidence.',
    "capture_errors": "Run `gittan doctor` in a terminal to see the capture error, then reinstall Gittan's hooks with `gittan setup`.",
    "cli_shadow": "Another, older Gittan install runs instead of this one. Reinstall with `curl -fsSL https://gittan.sh/install | bash`, then open a new terminal.",
    "git_repo_missing": "A project's git_repo path no longer exists. Update git_repo in timelog_projects.json to the repository's current path.",
    "git_missing": (
        "Install git, and Gittan can tell which project your work belongs to when the project is also on GitHub. "
        "Get it at https://git-scm.com/downloads. Gittan works without it too."
    ),
    "claude_retention": (
        "Claude Code deletes old chats. Hours Gittan has not read by then can be lost. To keep a year, add "
        '"cleanupPeriodDays": 365 to ~/.claude/settings.json. Gittan never changes that file.'
    ),
}

_PERMISSION_MARKERS = ("full disk access", "no read permission", "operation not permitted", "permission denied")


def _plain(cell: Any) -> str:
    if isinstance(cell, Text):
        return cell.plain.strip()
    if isinstance(cell, str):
        try:
            return Text.from_markup(cell).plain.strip()
        except Exception:  # noqa: BLE001 - a detail with stray brackets is still a detail
            return cell.strip()
    return str(cell).strip()


def _status(cell: Any) -> str:
    if isinstance(cell, str) and cell in _STATUS_BY_ICON:
        return _STATUS_BY_ICON[cell]
    plain = _plain(cell)
    return {"✓": "ok", "•": "na"}.get(plain, "warn")


def fix_for(name: str, status: str, detail: str) -> Optional[dict[str, str]]:
    """A plain fix for a warn/fail row, or None when there is nothing the person can do."""
    if status not in ("warn", "fail"):
        return None
    low = detail.lower()
    key: Optional[str] = None
    if low.startswith("liveness:"):
        # A source that has gone quiet is not an access problem; there is no fix to suggest.
        return None
    if any(marker in low for marker in _PERMISSION_MARKERS):
        key = "full_disk_access"
    elif "locked" in low:
        key = "close_app"
    elif name == "Project Config" and low.startswith("not found"):
        key = "run_setup"
    elif name.startswith("Worklog") and ("not found" in low or "(0/" in low):
        key = "worklog_missing"
    elif name.startswith("CLI"):
        key = "cli_shadow" if ("shadows" in low or "also on path" in low or "additional installs" in low) else "cli_path"
    elif name == "Evidence store" and "shadow log: off" in low:
        key = "shadow_log"
    elif name == "Git":
        key = "git_missing"
    elif name == "Claude Code history":
        key = "claude_retention"
    elif name == "Capture errors":
        key = "capture_errors"
    elif name == "Git commits" and "not found" in low:
        key = "git_repo_missing"
    elif status == "fail" and name in ("Chrome", "Screen Time", "Apple Mail", "Calendar", "Safari") and "not found" not in low:
        key = "full_disk_access"
    if key is None:
        return None
    if key == "full_disk_access" and sys.platform != "darwin":
        key = "read_permission"  # Full Disk Access is a Mac setting
    return {"key": key, "text": FIXES[key]}


def table_checks(table: Table) -> list[dict[str, Any]]:
    """The doctor table's rows as ``{name, status, detail, fix}`` dicts, in table order."""
    columns = [list(col.cells) for col in table.columns]
    if len(columns) < 3:
        return []
    checks: list[dict[str, Any]] = []
    for name_cell, status_cell, detail_cell in zip(columns[0], columns[1], columns[2]):
        name = _plain(name_cell)
        status = _status(status_cell)
        detail = _plain(detail_cell)
        checks.append({"name": name, "status": status, "detail": detail, "fix": fix_for(name, status, detail)})
    return checks


def evidence_codecs_check(codec_blocked: Iterable[str], hint: str) -> Optional[dict[str, Any]]:
    blocked = [str(s) for s in codec_blocked]
    if not blocked:
        return None
    return {
        "name": "Evidence codecs",
        "status": "fail",
        "detail": f"{', '.join(blocked)} disabled or degraded, so AI-session hours are under-counted.",
        "fix": {"key": "codecs", "text": hint},
    }


def doctor_payload(
    table: Table,
    *,
    next_steps: list[str],
    codec_blocked: Iterable[str] = (),
    codec_hint: str = "",
    offline: bool = False,
) -> dict[str, Any]:
    from core.cli_options import package_version

    checks = table_checks(table)
    codec_row = evidence_codecs_check(codec_blocked, codec_hint)
    if codec_row:
        checks.append(codec_row)
    counts = {key: 0 for key in ("ok", "warn", "fail", "na")}
    for check in checks:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    return {
        "version": DOCTOR_JSON_VERSION,
        "gittan": package_version(),
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "offline": offline,
        "ok": counts["fail"] == 0,
        "counts": counts,
        "checks": checks,
        "next_steps": [str(step) for step in next_steps],
    }
