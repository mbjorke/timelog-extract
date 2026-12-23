"""Doctor row for Claude Code's own clean-up of old chats.

Claude Code deletes transcripts under ``~/.claude/projects`` once they are older
than ``cleanupPeriodDays`` (default 30, minimum 1; documented at
https://code.claude.com/docs/en/claude-directory#cleaned-up-automatically).
Gittan reads 90 days back, so on a default install two of those three months can
be gone. This row says so. It only reads the setting; changing it is the
person's own choice, since keeping chats longer also keeps their content longer.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

CLAUDE_DEFAULT_CLEANUP_DAYS = 30
# How far back `gittan serve` reads on its first run.
GITTAN_READS_BACK_DAYS = 90

ROW_NAME = "Claude Code history"


def claude_cleanup_days(home: Path) -> int | None:
    """Days Claude Code keeps chats, or None while a broken settings file pauses its clean-up."""
    path = home / ".claude" / "settings.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CLAUDE_DEFAULT_CLEANUP_DAYS
    except (OSError, ValueError):
        return None
    if not isinstance(settings, dict):
        return None
    value = settings.get("cleanupPeriodDays", CLAUDE_DEFAULT_CLEANUP_DAYS)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return int(value) if value >= 1 else None


def add_claude_retention_row(
    table: Any,
    home: Path,
    *,
    ok_icon: str,
    warn_icon: str,
    style_muted: str,
) -> None:
    """Warn when Claude Code deletes chats sooner than Gittan reads back."""
    days = claude_cleanup_days(home)
    if days is None:
        detail = "Claude Code has paused its clean-up: ~/.claude/settings.json has an error. Run /status in Claude Code"
        table.add_row(ROW_NAME, ok_icon, f"[{style_muted}]{detail}[/{style_muted}]")
        return
    if days >= GITTAN_READS_BACK_DAYS:
        table.add_row(ROW_NAME, ok_icon, f"[{style_muted}]Claude Code keeps chats for {days} days[/{style_muted}]")
        return
    table.add_row(
        ROW_NAME,
        warn_icon,
        f"[{style_muted}]Claude Code deletes chats after {days} days. Hours Gittan has not read by then can be lost. "
        'To keep a year, set "cleanupPeriodDays": 365 in ~/.claude/settings.json. '
        f"Gittan never changes that file.[/{style_muted}]",
    )
