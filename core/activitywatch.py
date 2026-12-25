"""ActivityWatch presence: read which app was in front, and when nobody was there.

ActivityWatch (activitywatch.net) is a separate, open-source time tracker the
person installs. It keeps two streams in a SQLite file on the same computer: the
app and window title in front (``currentwindow``) and whether anybody used the
keyboard or mouse (``afkstatus``). Gittan reads both, and only when asked to with
``--activitywatch-source on``.

Evidence role: ``coverage_comparator`` (same class as Screen Time). The data never
becomes report events, so it cannot create project time or billable hours.

Where the data is: the classic app (Python server) writes
``aw-server/peewee-sqlite.v2.db`` and the Rust server writes
``aw-server-rust/sqlite.db``, both under ActivityWatch's own data folder. Somebody
who changed app has both, so every database found is read and time that is in
more than one of them counts once.

Privacy: nothing leaves the computer and nothing is written. The database is
opened read-only, and only app names, window titles and idle status are used.
"""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.screen_time import split_duration_by_local_day

ACTIVITYWATCH_SOURCE = "ActivityWatch"

#: Newest event older than this means the tracker has probably stopped.
STALE_AFTER_DAYS = 3

_PYTHON_DB = "peewee-sqlite.v2.db"
_RUST_DB = "sqlite.db"
_WINDOW = "currentwindow"
_AFK = "afkstatus"
# The Python database is indexed on start time only, so an event that began
# before the window is found by looking this much further back.
_LOOKBEHIND = timedelta(days=1)
_BUSY_TIMEOUT_SECONDS = 5
# Window events come from polling, so there is a sliver between two of them.
_POLL_GAP = timedelta(seconds=5)

Interval = Tuple[datetime, datetime]


@dataclass(frozen=True)
class ActivitySegment:
    """A stretch of active time with one app (and title) in front."""

    start: datetime
    end: datetime
    app: str = ""
    title: str = ""


@dataclass
class ActivityWatchResult:
    """What ActivityWatch saw in a report window."""

    databases: List[Path] = field(default_factory=list)
    spans: List[Interval] = field(default_factory=list)
    segments: List[ActivitySegment] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)


def activitywatch_data_roots(home: Path) -> list[Path]:
    """ActivityWatch's data folder on macOS, Linux and Windows."""
    windows = home / "AppData"
    return [
        home / "Library" / "Application Support" / "activitywatch",
        home / ".local" / "share" / "activitywatch",
        windows / "Local" / "activitywatch",
        windows / "Local" / "activitywatch" / "activitywatch",
        # Version 0.14.0 wrote to Roaming on Windows; later versions moved back.
        windows / "Roaming" / "activitywatch",
        windows / "Roaming" / "activitywatch" / "activitywatch",
    ]


def find_activitywatch_dbs(home: Path) -> list[Path]:
    """Every ActivityWatch database on this computer.

    Any server folder under the data folder counts, so a database is found also
    if an app keeps its own copy beside ``aw-server`` and ``aw-server-rust``.
    Test databases have other file names and are left out.
    """
    found: list[Path] = []
    for root in activitywatch_data_roots(home):
        for name in (_PYTHON_DB, _RUST_DB):
            found.extend(sorted(root.glob(f"*/{name}")))
    return found


def activitywatch_source_enabled(args: Any) -> tuple[bool, Optional[str]]:
    """Strictly opt-in: only ``--activitywatch-source on`` reads anything."""
    mode = str(getattr(args, "activitywatch_source", "off") or "off").strip().lower()
    if mode == "on":
        return True, None
    return False, "Consent/source setting disabled (opt-in: --activitywatch-source on)"


def _connect(path: Path) -> sqlite3.Connection:
    # Read in place: these files can grow large, and a read takes milliseconds.
    # In WAL mode it never blocks ActivityWatch's own writes; an older database can
    # be in "delete" mode, where a write waits for the read to finish.
    return sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=_BUSY_TIMEOUT_SECONDS
    )


def _from_ns(value: int) -> datetime:
    return datetime.fromtimestamp(0, timezone.utc) + timedelta(microseconds=int(value) // 1000)


def _parse_python_ts(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _buckets(conn: sqlite3.Connection, *, rust: bool) -> list[tuple[int, str, str]]:
    """``(key, type, hostname)`` of the window and idle buckets."""
    key, table = ("id", "buckets") if rust else ("key", "bucketmodel")
    return conn.execute(
        f"SELECT {key}, type, hostname FROM {table} WHERE type IN (?, ?)", (_WINDOW, _AFK)
    ).fetchall()


def _events(
    conn: sqlite3.Connection, bucket: int, dt_from: datetime, dt_to: datetime, *, rust: bool
) -> list[tuple[datetime, datetime, dict]]:
    """Events of one bucket that touch the window, clipped to it."""
    if rust:
        epoch = datetime.fromtimestamp(0, timezone.utc)
        rows = conn.execute(
            "SELECT starttime, endtime, data FROM events "
            "WHERE bucketrow = ? AND endtime >= ? AND starttime <= ? ORDER BY starttime",
            (
                bucket,
                (dt_from - epoch) // timedelta(microseconds=1) * 1000,
                (dt_to - epoch) // timedelta(microseconds=1) * 1000,
            ),
        )
    else:
        rows = conn.execute(
            "SELECT timestamp, duration, datastr FROM eventmodel "
            "WHERE bucket_id = ? AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp",
            (
                bucket,
                (dt_from - _LOOKBEHIND).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                # "~" sorts after "." and "+", so the last second is included.
                dt_to.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + "~",
            ),
        )
    out = []
    for first, second, raw in rows:
        if rust:
            start, end = _from_ns(first), _from_ns(second)
        else:
            start = _parse_python_ts(first)
            end = start + timedelta(seconds=float(second))
        start, end = max(start, dt_from), min(end, dt_to)
        if end <= start:
            continue
        data = json.loads(raw)
        out.append((start, end, data if isinstance(data, dict) else {}))
    return out


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def subtract_intervals(start: datetime, end: datetime, covered: list[Interval]) -> list[Interval]:
    """What is left of ``[start, end)`` outside ``covered`` (sorted, not overlapping)."""
    left: list[Interval] = []
    for i in range(bisect_right(covered, start, key=lambda c: c[1]), len(covered)):
        c_start, c_end = covered[i]
        if c_start >= end:
            break
        if c_start > start:
            left.append((start, c_start))
        start = max(start, c_end)
    if start < end:
        left.append((start, end))
    return left


def _label_active_time(
    active: list[Interval], windows: list[tuple[datetime, datetime, dict]]
) -> list[ActivitySegment]:
    """Cut the active time by the window in front; time without one has no app."""
    segments: list[ActivitySegment] = []
    first = 0
    for a_start, a_end in active:
        cursor = a_start
        while first < len(windows) and windows[first][1] <= a_start:
            first += 1
        for w_start, w_end, data in windows[first:]:
            if w_start >= a_end:
                break
            start, end = max(w_start, cursor), min(w_end, a_end)
            if end <= start:
                continue
            if start - cursor <= _POLL_GAP:
                start = cursor
            else:
                segments.append(ActivitySegment(cursor, start))
            app, title = (str(data.get(k) or "").strip() for k in ("app", "title"))
            segments.append(ActivitySegment(start, end, app, title))
            cursor = end
        if cursor < a_end:
            segments.append(ActivitySegment(cursor, a_end))
    return segments


def _read_db(path: Path, dt_from: datetime, dt_to: datetime) -> list[ActivitySegment]:
    """Active time in one database, per computer that reported to it."""
    rust = path.name == _RUST_DB
    active: Dict[str, list[Interval]] = defaultdict(list)
    windows: Dict[str, list[tuple[datetime, datetime, dict]]] = defaultdict(list)
    with closing(_connect(path)) as conn:
        for key, kind, host in _buckets(conn, rust=rust):
            events = _events(conn, key, dt_from, dt_to, rust=rust)
            if kind == _WINDOW:
                windows[host].extend(events)
            else:
                active[host].extend(
                    (s, e) for s, e, data in events if data.get("status") == "not-afk"
                )
    # A window stays in front while its owner is away, so a computer without idle
    # data says nothing about presence and is left out.
    segments: list[ActivitySegment] = []
    for host, intervals in active.items():
        in_front = sorted(windows[host], key=lambda row: row[0])
        segments.extend(_label_active_time(merge_intervals(intervals), in_front))
    return segments


def collect_activitywatch(dt_from: datetime, dt_to: datetime, *, home: Path) -> ActivityWatchResult:
    """Read the window from every database; one that fails is named in ``problems``."""
    result = ActivityWatchResult(databases=find_activitywatch_dbs(home))
    covered: list[Interval] = []
    for path in result.databases:
        try:
            segments = _read_db(path, dt_from, dt_to)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            result.problems.append(f"could not read {path.parent.name}/{path.name}: {exc}")
            continue
        fresh: list[Interval] = []
        cursor = dt_from
        for seg in sorted(segments, key=lambda s: s.start):
            # Two computers in one database can be in use at the same moment.
            seg_start, cursor = max(seg.start, cursor), max(seg.end, cursor)
            for start, end in subtract_intervals(seg_start, seg.end, covered):
                result.segments.append(ActivitySegment(start, end, seg.app, seg.title))
                fresh.append((start, end))
        covered = merge_intervals([*covered, *fresh])
    result.segments.sort(key=lambda s: s.start)
    result.spans = covered
    return result


def newest_activity(path: Path) -> Dict[str, Optional[datetime]]:
    """When the window and idle streams last wrote. Reads times only."""
    rust = path.name == _RUST_DB
    newest: Dict[str, Optional[datetime]] = {_WINDOW: None, _AFK: None}
    with closing(_connect(path)) as conn:
        for key, kind, _host in _buckets(conn, rust=rust):
            if rust:
                row = conn.execute(
                    "SELECT MAX(endtime) FROM events WHERE bucketrow = ?", (key,)
                ).fetchone()
                seen = _from_ns(row[0]) if row and row[0] is not None else None
            else:
                row = conn.execute(
                    "SELECT timestamp, duration FROM eventmodel WHERE bucket_id = ? "
                    "ORDER BY timestamp DESC LIMIT 1",
                    (key,),
                ).fetchone()
                seen = (
                    _parse_python_ts(row[0]) + timedelta(seconds=float(row[1])) if row else None
                )
            known = newest[kind]
            if seen is not None and (known is None or seen > known):
                newest[kind] = seen
    return newest


def collect_activitywatch_status(
    *,
    args: Any,
    dt_from: datetime,
    dt_to: datetime,
    collector_status: Dict[str, Dict[str, Any]],
    home: Path,
    local_tz: Any,
) -> Optional[ActivityWatchResult]:
    """Run the source if it is on, and say in ``collector_status`` how it went."""
    enabled, reason = activitywatch_source_enabled(args)
    if not enabled:
        collector_status[ACTIVITYWATCH_SOURCE] = {"enabled": False, "reason": reason, "days": 0}
        return None

    result = collect_activitywatch(dt_from, dt_to, home=home)
    if not result.databases:
        reason = "ActivityWatch database not found"
    elif result.problems:
        reason = "; ".join(result.problems)
    elif not result.spans:
        reason = "no activity in this period; `gittan doctor` shows when it last recorded"
    else:
        reason = ""
    seconds_by_day = activity_seconds_by_day(result.spans, local_tz)
    collector_status[ACTIVITYWATCH_SOURCE] = {
        "enabled": True,
        "reason": reason,
        "days": len(seconds_by_day),
        "presence_hours": round(sum(seconds_by_day.values()) / 3600.0, 2),
        "span_count": len(result.spans),
    }
    return result


def activity_seconds_by_day(spans: Iterable[Interval], local_tz: Any) -> Dict[str, float]:
    by_day: Dict[str, float] = defaultdict(float)
    for start, end in spans:
        for day, seconds in split_duration_by_local_day(start, end, local_tz):
            by_day[day] += seconds
    return dict(by_day)
