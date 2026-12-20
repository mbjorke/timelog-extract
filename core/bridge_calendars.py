"""Pick calendars in hive: which one is a time report, which ones are meetings.

A freelancer who blocks her time in a "Tid" calendar saw 4 of 16.5 hours in
hive, because calendars only count once they are named in
``~/.gittan/calendar-names`` (or ``GITTAN_CALENDAR_NAMES``), and nothing in hive
said so (onboarding UX walk, Elin). This route lists the local calendars and
writes that file.

Roles (see collectors/calendar.py): ``primary_claim`` blocks count as worked
time; ``scheduled_context`` events (meetings) are shown as context only.
Reads macOS Calendar, which is also where Google and iCloud calendars synced to
the Mac are stored.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Callable, Optional

from collectors.calendar import (
    ROLE_PRIMARY_CLAIM,
    ROLE_SCHEDULED_CONTEXT,
    _iter_calendar_rows,
    detect_calendar_db,
    parse_calendar_roles,
)
from core.bridge_sync import ENV_CALENDAR_NAMES, _read_calendar_names_file, resolve_calendar_names

CALENDAR_NAMES_FILE = "calendar-names"
RECENT_DAYS = 30
MAX_CALENDARS = 50
_ROLES = {ROLE_PRIMARY_CLAIM, ROLE_SCHEDULED_CONTEXT}


def _titles(db_path: Path) -> list[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT DISTINCT title FROM Calendar WHERE title IS NOT NULL").fetchall()
    finally:
        conn.close()
    return sorted({str(r[0]).strip() for r in rows if str(r[0] or "").strip()}, key=str.lower)


def list_calendars(home: Optional[Path] = None) -> tuple[list[dict], str]:
    """([{title, recentEvents}], status) for the local calendar store."""
    db_path, status = detect_calendar_db(home if home is not None else Path.home())
    if db_path is None:
        return [], status
    now = datetime.now(timezone.utc)
    counts: Counter = Counter()
    try:
        for cal_title, _summary, _start, _end in _iter_calendar_rows(db_path, now - timedelta(days=RECENT_DAYS), now):
            counts[cal_title] += 1
        titles = _titles(db_path)
    except sqlite3.Error as exc:
        return [], f"Calendar database unreadable: {exc}"
    out = [{"title": t, "recentEvents": counts.get(t, 0)} for t in titles]
    out.sort(key=lambda c: (-c["recentEvents"], c["title"].lower()))
    return out[:MAX_CALENDARS], "ok"


def _source(data_dir: Optional[Path], projects_config: Path) -> str:
    if os.environ.get(ENV_CALENDAR_NAMES, "").strip():
        return "env"
    if data_dir is not None and _read_calendar_names_file(data_dir / CALENDAR_NAMES_FILE):
        return "file"
    return "config" if resolve_calendar_names(projects_config, None) else "none"


def calendars_status(projects_config: Path, data_dir: Optional[Path], home: Optional[Path] = None) -> dict:
    available, status = list_calendars(home)
    roles = parse_calendar_roles(resolve_calendar_names(projects_config, data_dir))
    return {
        "status": status,
        "available": available,
        "selected": [{"title": c["title"], "role": roles[c["title"].lower()]} for c in available if c["title"].lower() in roles],
        "source": _source(data_dir, projects_config),
    }


def _write_names(path: Path, entries: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "# Written by hive (Inställningar > Kalendrar). One calendar per line: name:role\n"
    body += "".join(f"{title}:{role}\n" for title, role in entries)
    fd, tmp = tempfile.mkstemp(prefix=".calendar-names-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def handle_calendars(
    body: dict,
    *,
    projects_config: Path,
    data_dir: Optional[Path],
    lock: Lock,
    on_saved: Callable[[], None] = lambda: None,
    home: Optional[Path] = None,
) -> tuple[int, dict]:
    """Bridge route ``calendars``: action show | set."""
    action = body.get("action")
    if action == "show":
        return 200, {"ok": True, "data": calendars_status(projects_config, data_dir, home)}
    if action != "set":
        return 400, {"error": "action must be show or set"}
    if data_dir is None:
        return 200, {"ok": False, "data": None, "output": "Gittan's data folder could not be found."}
    picks = body.get("calendars")
    if not isinstance(picks, list) or len(picks) > MAX_CALENDARS:
        return 400, {"error": f"calendars must be a list of at most {MAX_CALENDARS}"}
    known = {c["title"].lower(): c["title"] for c in list_calendars(home)[0]}
    entries: list[tuple[str, str]] = []
    for pick in picks:
        if not isinstance(pick, dict):
            return 400, {"error": "each calendar is {title, role}"}
        title, role = pick.get("title"), pick.get("role")
        if not isinstance(title, str) or title.lower() not in known:
            return 400, {"error": "unknown calendar"}
        if role not in _ROLES:
            return 400, {"error": f"role must be {ROLE_PRIMARY_CLAIM} or {ROLE_SCHEDULED_CONTEXT}"}
        real = known[title.lower()]
        if any(ch in real for ch in ",:#\n\r"):
            return 400, {"error": "this calendar's name has , : or # in it; rename it to use it in Gittan"}
        entries.append((real, role))
    path = data_dir / CALENDAR_NAMES_FILE
    with lock:
        if entries:
            _write_names(path, entries)
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
    on_saved()
    return 200, {"ok": True, "data": calendars_status(projects_config, data_dir, home)}
