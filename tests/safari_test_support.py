"""Shared fixtures for Safari collector tests (not a test module)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from collectors.safari import utc_to_cocoa


def make_safari_db(path: Path) -> None:
    """Create a minimal Safari History.db at *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE history_items (
            id INTEGER PRIMARY KEY,
            url TEXT NOT NULL
        );
        CREATE TABLE history_visits (
            id INTEGER PRIMARY KEY,
            history_item INTEGER NOT NULL,
            visit_time REAL NOT NULL,
            title TEXT
        );
        """
    )
    conn.commit()
    conn.close()


def insert_visit(db_path: Path, url: str, title: str, ts: datetime) -> None:
    """Insert one Safari visit. *ts* must be timezone-aware."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute("INSERT INTO history_items (url) VALUES (?)", (url,))
    item_id = cur.lastrowid
    cur.execute(
        "INSERT INTO history_visits (history_item, visit_time, title) VALUES (?, ?, ?)",
        (item_id, utc_to_cocoa(ts), title),
    )
    conn.commit()
    conn.close()


def make_event(source, ts, detail, project, anchors=None):
    event = {"source": source, "timestamp": ts, "detail": detail, "project": project}
    if anchors:
        event["anchors"] = anchors
    return event


def safari_home(root: Path) -> Path:
    history = root / "Library" / "Safari" / "History.db"
    make_safari_db(history)
    return history
