"""The ActivityWatch row in ``gittan doctor``: is it there, and still recording?

A tracker that stopped looks the same as a quiet week, so the row warns when the
newest data is old. It reads times only, never app names or titles.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from core.activitywatch import STALE_AFTER_DAYS, find_activitywatch_dbs, newest_activity

_DOC = "docs/sources/activitywatch-integration.md"


def activitywatch_doctor_row(home: Path, *, now: Optional[datetime] = None) -> tuple[str, str]:
    """``(status, detail)`` with status ``ok``, ``warn`` or ``na``."""
    now = now or datetime.now(timezone.utc)
    databases = find_activitywatch_dbs(home)
    if not databases:
        return "na", f"Not found (optional, for time in apps without logs; see {_DOC})"

    window: Optional[datetime] = None
    idle: Optional[datetime] = None
    problems = []
    for path in databases:
        try:
            newest = newest_activity(path)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            problems.append(f"Could not read {path.parent.name}/{path.name}: {exc}")
            continue
        window = max(filter(None, (window, newest["currentwindow"])), default=None)
        idle = max(filter(None, (idle, newest["afkstatus"])), default=None)

    if problems:
        return "warn", "; ".join(problems)
    if idle is None:
        return "warn", (
            "No idle data, so Gittan cannot tell when you were at the computer. "
            "Check that aw-watcher-afk is running in ActivityWatch"
        )
    limit = timedelta(days=STALE_AFTER_DAYS)
    if now - idle > limit:
        return "warn", (
            f"Stopped recording: newest data is from {idle.astimezone().date().isoformat()}, "
            f"{(now - idle).days} days ago. Start ActivityWatch again"
        )
    if window is None or idle - window > limit:
        since = f" since {window.astimezone().date().isoformat()}" if window else ""
        return "warn", (
            f"No app or window names{since}. Check that aw-watcher-window is running, and on "
            "a Mac that ActivityWatch is allowed under Privacy & Security > Accessibility"
        )
    return "ok", (
        f"Recording, newest data {idle.astimezone().strftime('%Y-%m-%d %H:%M')}; "
        "opt-in via --activitywatch-source on (read-only, never changes hours)"
    )
