"""Days that are over, kept in a small database so a report reads only recent ones again.

Reading 90 days takes many seconds, nearly all of it in logs of days that no longer
change. The slow local sources are therefore read once per day and kept in
``days.sqlite3`` in Gittan's cache folder (never in ``~/.gittan``: these are raw traces,
and that folder can be pushed). Everything after collection runs as usual, so sessions
bound to a project, shadow-log replay and hour rules always apply to every day.

A day is read again when:

- it is one of the last days (:data:`OPEN_DAYS`), as late traces still arrive;
- it was read more than :data:`KEEP_DAYS` ago;
- project rules, collection options, time zone or Gittan's version changed;
- the source found nothing at all, or had something to tell the person. A source
  that just got permission to read must not be hidden by an earlier empty answer.

Sources edited afterwards or read over the network (worklog, calendar, Toggl, GitHub)
are not in :data:`STORED_SOURCES`. Any trouble with the database means a plain read.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from core.cli_options import package_version
from core.config import gittan_data_dir, private_cache_root
from core.runtime_collectors import NotedEvents

STORED_SOURCES = frozenset(
    {
        "Apple Mail",
        "Claude Code CLI",
        "Claude Desktop (Code)",
        "Cursor",
        "Devin Desktop",
        "Lovable (desktop)",
    }
)
OPEN_DAYS = 3
KEEP_DAYS = 7
# More separate gaps than this are read as one period.
_MAX_READS = 3
_FORMAT = 1
_COLLECTION_OPTIONS = (
    "attribution_classifier",
    "chrome_collapse_minutes",
    "chrome_contains_url",
    "chrome_raw",
    "email",
    "gap_minutes",
    "lovable_noise_profile",
    "noise_profile",
)

Event = Dict[str, Any]
Collector = Callable[[Any, datetime, datetime], List[Event]]
Span = Tuple[date, date]

_DAY = timedelta(days=1)


def _dump(events: List[Event]) -> str:
    return json.dumps([{**ev, "timestamp": ev["timestamp"].isoformat()} for ev in events], ensure_ascii=False)


def _load(text: str) -> List[Event]:
    return [{**ev, "timestamp": datetime.fromisoformat(ev["timestamp"])} for ev in json.loads(text)]


def _spans(days: Iterable[date]) -> List[Span]:
    """Neighbouring days as (first, last) pairs."""
    spans: List[Span] = []
    for day in sorted(days):
        if spans and day - spans[-1][1] == _DAY:
            spans[-1] = (spans[-1][0], day)
        else:
            spans.append((day, day))
    return spans


class StoredDays:
    def __init__(self, path: Path, rules: str, local_tz: Any, *, today: Optional[date] = None) -> None:
        self.path = path
        self.rules = rules
        self.local_tz = local_tz
        self.today = today or datetime.now(local_tz).date()

    @classmethod
    def for_run(cls, args: Any, profiles: Any, home: Path, local_tz: Any) -> Optional["StoredDays"]:
        if getattr(args, "stored_days", "off") != "on":
            return None
        basis = {
            "format": _FORMAT,
            "version": package_version(),
            "home": str(home),
            "zone": [str(local_tz), str(datetime.now(local_tz).utcoffset())],
            "options": {name: getattr(args, name, None) for name in _COLLECTION_OPTIONS},
            "profiles": profiles,
        }
        rules = hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        try:
            folder = private_cache_root(gittan_data_dir(None if home == Path.home() else home))
        except OSError:
            return None
        return cls(folder / "days.sqlite3", rules, local_tz)

    def collect(self, source: str, collector: Collector, profiles: Any, dt_from: datetime, dt_to: datetime) -> List[Event]:
        """The same events as ``collector(profiles, dt_from, dt_to)``, from the database where it has them."""
        first, last = self._day(dt_from), self._day(dt_to)
        whole = dt_from == self._start(first) and dt_to >= self._end(last)
        settled = {first + _DAY * n for n in range((last - first).days + 1)} if whole else set()
        settled = {day for day in settled if day <= self.today - _DAY * OPEN_DAYS}
        if source not in STORED_SOURCES or not settled:
            return collector(profiles, dt_from, dt_to)

        known = self._read(source, settled)
        to_read = _spans(day for n in range((last - first).days + 1) if (day := first + _DAY * n) not in known)
        if not known or len(to_read) > _MAX_READS:
            known, to_read = {}, [(first, last)]

        note = ""
        events: List[Event] = [ev for day in sorted(known) for ev in known[day]]
        for start, end in to_read:
            # Collectors thin out close traces, counted from where they begin. A day
            # of run-up gives the same choice as reading the whole period at once.
            begin = self._start(start if start == first else start - _DAY)
            found = collector(profiles, begin, dt_to if end == last else self._end(end))
            by_day: Dict[date, List[Event]] = {}
            for event in found:
                by_day.setdefault(self._day(event["timestamp"]), []).append(event)
            fresh = {day: by_day.get(day, []) for day in (start + _DAY * n for n in range((end - start).days + 1))}
            if len(to_read) == 1 and not known:
                events = found
            else:
                events.extend(ev for day in fresh for ev in fresh[day])
            said = getattr(found, "note", "")
            note = note or said
            if any(fresh.values()) and not said:
                self._write(source, {day: evs for day, evs in fresh.items() if day in settled})
        return NotedEvents(events, note) if note else events

    def _day(self, moment: datetime) -> date:
        return moment.astimezone(self.local_tz).date()

    def _start(self, day: date) -> datetime:
        return datetime.combine(day, day_time.min, tzinfo=self.local_tz)

    def _end(self, day: date) -> datetime:
        return datetime.combine(day, day_time.max, tzinfo=self.local_tz)

    def _open(self) -> sqlite3.Connection:
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        db = sqlite3.connect(self.path, timeout=2)
        db.execute(
            "CREATE TABLE IF NOT EXISTS days (rules TEXT, source TEXT, day TEXT, read_at REAL, events TEXT,"
            " PRIMARY KEY (rules, source, day))"
        )
        return db

    def _read(self, source: str, days: set[date]) -> Dict[date, List[Event]]:
        if not self.path.exists():
            return {}
        try:
            with closing(self._open()) as db:
                rows = db.execute(
                    "SELECT day, events FROM days WHERE rules = ? AND source = ? AND day BETWEEN ? AND ? AND read_at > ?",
                    (self.rules, source, min(days).isoformat(), max(days).isoformat(), time.time() - KEEP_DAYS * 86400),
                ).fetchall()
            return {date.fromisoformat(day): _load(text) for day, text in rows}
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            return {}

    def _write(self, source: str, days: Dict[date, List[Event]]) -> None:
        try:
            rows = []
            for day, events in days.items():
                text = _dump(events)
                if _load(text) != events:
                    return  # something JSON cannot carry: read this source every time
                rows.append((self.rules, source, day.isoformat(), time.time(), text))
            with closing(self._open()) as db, db:
                db.execute("DELETE FROM days WHERE read_at <= ?", (time.time() - KEEP_DAYS * 86400,))
                db.executemany("INSERT OR REPLACE INTO days VALUES (?, ?, ?, ?, ?)", rows)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            pass  # only a convenience: the report itself was read
