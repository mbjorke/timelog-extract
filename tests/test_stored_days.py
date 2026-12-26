"""Finished days come from the database, and give the same events as reading everything."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from argparse import Namespace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from core.runtime_collectors import NotedEvents
from core.stored_days import StoredDays

TZ = timezone(timedelta(hours=2))
TODAY = date(2026, 12, 26)
SOURCE = "Claude Code CLI"


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def _bounds(first: date, last: date) -> tuple[datetime, datetime]:
    return _at(first, 0), datetime.combine(last, datetime.max.time(), tzinfo=TZ)


class Source:
    """Traces every 7 minutes around midnight, thinned to 12 as the real collectors do."""

    def __init__(self) -> None:
        self.reads: list[tuple[date, date]] = []
        self.extra: list[dict] = []
        self.empty = False
        self.note = ""

    def __call__(self, _profiles, start, end):
        self.reads.append((start.astimezone(TZ).date(), end.astimezone(TZ).date()))
        if self.empty:
            return []
        kept, stamp = [], _at(TODAY - timedelta(days=60), 0)
        while stamp <= _at(TODAY, 23, 59):
            local = stamp.astimezone(TZ)
            if start <= stamp <= end and (local.hour >= 22 or local.hour < 2):
                if not kept or stamp - kept[-1]["timestamp"] >= timedelta(minutes=12):
                    kept.append({"source": SOURCE, "timestamp": stamp, "detail": f"Arbete å {stamp:%d %H:%M}", "project": "kettu", "anchors": {"dir": "x"}})
            stamp += timedelta(minutes=7)
        kept += [ev for ev in self.extra if start <= ev["timestamp"] <= end]
        return NotedEvents(kept, self.note) if self.note else kept


def _sorted(events):
    return sorted(events, key=lambda ev: (ev["timestamp"], ev["detail"]))


class StoredDaysTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "days.sqlite3"
        self.source = Source()

    def _collect(self, first: date, last: date = TODAY, *, rules: str = "a", today: date = TODAY, source: str = SOURCE):
        return StoredDays(self.path, rules, TZ, today=today).collect(source, self.source, [], *_bounds(first, last))

    def _full(self, first: date, last: date = TODAY):
        return _sorted(Source()(None, *_bounds(first, last)))

    def test_only_open_days_are_read_again_with_the_same_events(self):
        first = TODAY - timedelta(days=30)
        self.assertEqual(_sorted(self._collect(first)), self._full(first))
        self.assertEqual(_sorted(self._collect(first)), self._full(first))
        # The run-up day before the first open day is read but not counted twice.
        self.assertEqual(self.source.reads, [(first, TODAY), (TODAY - timedelta(days=3), TODAY)])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_a_finished_month_is_not_read_at_all(self):
        whole = TODAY - timedelta(days=50)
        self._collect(whole)
        self.source.reads.clear()
        first, last = date(2026, 11, 10), date(2026, 11, 30)
        self.assertEqual(_sorted(self._collect(first, last)), [ev for ev in self._full(whole) if first <= ev["timestamp"].date() <= last])
        self.assertEqual(self.source.reads, [])

    def test_a_longer_period_reads_the_days_that_are_missing(self):
        self._collect(TODAY - timedelta(days=10))
        self.source.reads.clear()
        first, seam = TODAY - timedelta(days=30), TODAY - timedelta(days=10)
        got, full = _sorted(self._collect(first)), self._full(first)
        self.assertEqual([ev for ev in got if ev["timestamp"].date() < seam], [ev for ev in full if ev["timestamp"].date() < seam])
        # Work past midnight where two reads meet: which of its traces are kept can differ, by less than the 12 minutes.
        for ours in got:
            nearest = min(abs(ours["timestamp"] - theirs["timestamp"]) for theirs in full)
            self.assertLess(nearest, timedelta(minutes=12))
        self.assertLessEqual(abs(len(got) - len(full)), 1)
        self.assertEqual(self.source.reads, [(first, TODAY - timedelta(days=11)), (TODAY - timedelta(days=3), TODAY)])

    def test_new_rules_or_a_week_mean_a_full_read(self):
        first = TODAY - timedelta(days=10)
        self._collect(first)
        self._collect(first, rules="b")
        self.assertEqual(self.source.reads[-1], (first, TODAY))
        with mock.patch("core.stored_days.time.time", return_value=time.time() + 8 * 86400):
            self._collect(first)
            self.assertEqual(self.source.reads[-1], (first, TODAY))
            self._collect(first)
        self.assertEqual(self.source.reads[-1], (TODAY - timedelta(days=3), TODAY))
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT DISTINCT rules FROM days").fetchall(), [("a",)])

    def test_empty_answers_and_warnings_are_not_kept(self):
        first = TODAY - timedelta(days=10)
        self.source.empty = True
        self.assertEqual(self._collect(first), [])
        self.source.empty = False
        self.source.note = "Could not read all of it"
        self.assertEqual(self._collect(first).note, "Could not read all of it")
        self.source.note = ""
        self.assertEqual(_sorted(self._collect(first)), self._full(first))
        self.assertEqual(self.source.reads, [(first, TODAY)] * 3)

    def test_other_sources_and_unusual_events_are_always_read(self):
        first = TODAY - timedelta(days=10)
        for _ in range(2):
            self._collect(first, source="TIMELOG.md")
        self.source.extra = [{"source": SOURCE, "timestamp": _at(first, 12), "detail": "x", "project": "p", "odd": (1, 2)}]
        for _ in range(2):
            self.assertIn((1, 2), [ev.get("odd") for ev in self._collect(first)])
        self.assertEqual(self.source.reads, [(first, TODAY)] * 4)

    def test_a_broken_database_is_only_slower(self):
        self.path.write_bytes(b"not a database, but long enough to be read as one" * 40)
        first = TODAY - timedelta(days=10)
        self.assertEqual(_sorted(self._collect(first)), self._full(first))

    def test_off_unless_asked_and_keyed_on_the_project_rules(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GITTAN_HOME": tmp}):
            self.assertIsNone(StoredDays.for_run(Namespace(), [], Path.home(), TZ))
            args = Namespace(stored_days="on")
            one = StoredDays.for_run(args, [{"name": "kettu", "match_terms": ["a"]}], Path.home(), TZ)
            two = StoredDays.for_run(args, [{"name": "kettu", "match_terms": ["b"]}], Path.home(), TZ)
            self.assertNotEqual(one.rules, two.rules)
            zones = [StoredDays.for_run(args, [], Path.home(), zone).rules for zone in (timezone(timedelta(0)), ZoneInfo("Africa/Abidjan"))]
            self.assertNotEqual(*zones)
            self.assertEqual(one.path, Path(tmp) / "cache" / "days.sqlite3")


class StoredReportTests(unittest.TestCase):
    """The whole command, with a real Claude Code log."""

    def test_the_report_is_the_same(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            log = home / ".claude" / "projects" / "-work-kettu-portal" / "s.jsonl"
            log.parent.mkdir(parents=True)
            now = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
            rows = [
                {"type": "user", "timestamp": (now - timedelta(days=d, minutes=-m)).isoformat(), "cwd": "/work/kettu-portal", "sessionId": f"s{d}", "message": {"role": "user", "content": f"Bygg vy {d} {m}"}}
                for d in range(1, 25) for m in (0, 6, 13, 29)
            ]
            log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            config = home / ".gittan" / "timelog_projects.json"
            config.parent.mkdir()
            config.write_text(json.dumps({"projects": [{"name": "kettu", "match_terms": ["kettu-portal"]}]}), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k not in ("GITTAN_HOME", "XDG_CACHE_HOME", "GITTAN_PROJECTS_CONFIG")}
            root = Path(__file__).resolve().parent.parent

            def report(stored: str) -> dict:
                done = subprocess.run(
                    [sys.executable, str(root / "timelog_extract.py"), "report", "--projects-config", str(config), "--from", (now - timedelta(days=20)).date().isoformat(), "--to", now.date().isoformat(),
                     "--screen-time", "off", "--github-source", "off", "--format", "json", "--quiet", "--stored-days", stored],
                    cwd=home, env={**env, "HOME": tmp}, capture_output=True, text=True, timeout=60, check=True,
                )
                return json.loads(done.stdout)

            plain, first, second = report("off"), report("on"), report("on")
            self.assertGreater(len(plain["days"]), 15)
            self.assertEqual(plain["days"], first["days"])
            self.assertEqual(plain["days"], second["days"])
            self.assertEqual(plain["projects"], second["projects"])
            self.assertEqual(plain["collector_status"][SOURCE]["events"], second["collector_status"][SOURCE]["events"])
            found = list(home.rglob("days.sqlite3"))
            self.assertEqual(len(found), 1)
            self.assertNotIn(".gittan", found[0].parts)


if __name__ == "__main__":
    unittest.main()
