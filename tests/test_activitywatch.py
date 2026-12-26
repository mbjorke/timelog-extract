"""ActivityWatch source: made-up databases only, in both formats it writes."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rich.console import Console

import core.report_service as report_service
from core.activity_gaps import ActivityGapReport, find_activity_gaps
from core.activitywatch import (
    ACTIVITYWATCH_SOURCE,
    collect_activitywatch,
    collect_activitywatch_status,
    find_activitywatch_dbs,
)
from core.doctor_activitywatch_row import activitywatch_doctor_row
from core.engine_api import run_report_payload
from core.sources import COVERAGE_COMPARATOR, get_source_role
from outputs.activity_gaps import print_activity_gaps

UTC = timezone.utc
DAY = datetime(2026, 3, 10, tzinfo=UTC)
MAC_ROOT = ("Library", "Application Support", "activitywatch")


def at(hour: int, minute: int = 0) -> datetime:
    return DAY + timedelta(hours=hour, minutes=minute)


def window(start, end, app, title=""):
    return ("currentwindow", start, end, {"app": app, "title": title})


def here(start, end):
    return ("afkstatus", start, end, {"status": "not-afk"})


def away(start, end):
    return ("afkstatus", start, end, {"status": "afk"})


def _data_dir(home: Path, server: str) -> Path:
    path = home.joinpath(*MAC_ROOT, server)
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_python_db(home: Path, events, host="mac") -> Path:
    """Same tables and text timestamps as aw-core 0.6.0 (PeeweeStorage)."""
    path = _data_dir(home, "aw-server") / "peewee-sqlite.v2.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(
            "CREATE TABLE bucketmodel (key INTEGER PRIMARY KEY, id TEXT, created TEXT, "
            "name TEXT, type TEXT, client TEXT, hostname TEXT, datastr TEXT);"
            "CREATE TABLE eventmodel (id INTEGER PRIMARY KEY, bucket_id INTEGER, "
            "timestamp TEXT, duration DECIMAL, datastr TEXT);"
        )
        keys = {}
        for kind, start, end, data in events:
            if kind not in keys:
                keys[kind] = conn.execute(
                    "INSERT INTO bucketmodel (id, type, hostname) VALUES (?, ?, ?)",
                    (f"{kind}_{host}", kind, host),
                ).lastrowid
            conn.execute(
                "INSERT INTO eventmodel (bucket_id, timestamp, duration, datastr) VALUES (?,?,?,?)",
                (keys[kind], start.isoformat(" "), (end - start).total_seconds(), json.dumps(data)),
            )
    return path


def write_rust_db(home: Path, events, host="mac", server="aw-server-rust") -> Path:
    """Same tables and nanosecond times as aw-server-rust's datastore."""
    path = _data_dir(home, server) / "sqlite.db"
    epoch = datetime(1970, 1, 1, tzinfo=UTC)

    def ns(ts):
        return (ts - epoch) // timedelta(microseconds=1) * 1000

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(
            "CREATE TABLE buckets (id INTEGER PRIMARY KEY, name TEXT, type TEXT, "
            "client TEXT, hostname TEXT, created TEXT, data TEXT);"
            "CREATE TABLE events (id INTEGER PRIMARY KEY, bucketrow INTEGER, "
            "starttime INTEGER, endtime INTEGER, data TEXT);"
        )
        keys = {}
        for kind, start, end, data in events:
            if kind not in keys:
                keys[kind] = conn.execute(
                    "INSERT INTO buckets (name, type, hostname) VALUES (?, ?, ?)",
                    (f"{kind}_{host}", kind, host),
                ).lastrowid
            conn.execute(
                "INSERT INTO events (bucketrow, starttime, endtime, data) VALUES (?,?,?,?)",
                (keys[kind], ns(start), ns(end), json.dumps(data)),
            )
    return path


class TempHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def collect(self, start=DAY, end=DAY + timedelta(days=1)):
        return collect_activitywatch(start, end, home=self.home)

    def status(self, mode="on"):
        status = {}
        collect_activitywatch_status(
            args=argparse.Namespace(activitywatch_source=mode),
            dt_from=DAY,
            dt_to=DAY + timedelta(days=1),
            collector_status=status,
            home=self.home,
            local_tz=UTC,
        )
        return status[ACTIVITYWATCH_SOURCE]


class ReadingTests(TempHome):
    WEEKDAY = [
        window(at(9), at(9, 40), "Pages", "Offer"),
        window(at(9, 40), at(12), "Numbers", "Budget"),
        here(at(9), at(10)),
        away(at(10), at(11)),
        here(at(11), at(11, 30)),
    ]

    def test_both_formats_give_the_same_active_time_without_the_pause(self):
        expected = [
            (at(9), at(9, 40), "Pages", "Offer"),
            (at(9, 40), at(10), "Numbers", "Budget"),
            (at(11), at(11, 30), "Numbers", "Budget"),
        ]
        for write in (write_python_db, write_rust_db):
            with self.subTest(write.__name__), tempfile.TemporaryDirectory() as tmp:
                write(Path(tmp), self.WEEKDAY)
                got = collect_activitywatch(DAY, DAY + timedelta(days=1), home=Path(tmp))
                self.assertEqual(
                    [(s.start, s.end, s.app, s.title) for s in got.segments], expected
                )
                self.assertEqual(got.spans, [(at(9), at(10)), (at(11), at(11, 30))])
                self.assertEqual(got.problems, [])

    def test_event_across_the_edge_of_the_period_is_cut_to_it(self):
        for write in (write_python_db, write_rust_db):
            with self.subTest(write.__name__), tempfile.TemporaryDirectory() as tmp:
                write(Path(tmp), [here(at(9), at(11)), here(at(13), at(14))])
                got = collect_activitywatch(at(10), at(12), home=Path(tmp))
                self.assertEqual(got.spans, [(at(10), at(11))])

    def test_time_in_both_databases_counts_once(self):
        write_python_db(self.home, [here(at(9), at(10)), window(at(9), at(10), "Pages")])
        write_rust_db(self.home, [here(at(9, 30), at(11)), window(at(9, 30), at(11), "Mail")])
        got = self.collect()
        self.assertEqual(got.spans, [(at(9), at(11))])
        self.assertEqual(
            [(s.start, s.end, s.app) for s in got.segments],
            [(at(9), at(10), "Pages"), (at(10), at(11), "Mail")],
        )

    def test_window_without_idle_data_is_not_presence(self):
        write_python_db(self.home, [window(at(0), at(23), "Finder")])
        self.assertEqual(self.collect().spans, [])

    def test_presence_without_window_names_is_kept(self):
        write_python_db(self.home, [here(at(9), at(10))])
        self.assertEqual([(s.app, s.title) for s in self.collect().segments], [("", "")])

    def test_sliver_between_two_windows_belongs_to_the_next(self):
        second = timedelta(seconds=1)
        write_python_db(
            self.home,
            [
                here(at(9), at(10)),
                window(at(9), at(9, 30) - second, "Pages"),
                window(at(9, 30), at(9, 40), "Mail"),
                window(at(9, 50), at(10), "Mail"),
            ],
        )
        self.assertEqual(
            [(s.start, s.end, s.app) for s in self.collect().segments],
            [
                (at(9), at(9, 30) - second, "Pages"),
                (at(9, 30) - second, at(9, 40), "Mail"),
                (at(9, 40), at(9, 50), ""),
                (at(9, 50), at(10), "Mail"),
            ],
        )

    def test_finds_any_server_folder_but_not_test_databases(self):
        found = write_rust_db(self.home, [here(at(9), at(10))], server="aw-tauri")
        (_data_dir(self.home, "aw-server") / "peewee-sqlite-testing.v2.db").touch()
        self.assertEqual(find_activitywatch_dbs(self.home), [found])

    def test_the_database_is_not_changed(self):
        path = write_python_db(self.home, self.WEEKDAY)
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.collect()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)


class StatusTests(TempHome):
    def test_off_reads_nothing(self):
        write_python_db(self.home, [here(at(9), at(10))])
        with patch("core.activitywatch.sqlite3.connect") as connect:
            row = self.status(mode="off")
        connect.assert_not_called()
        self.assertFalse(row["enabled"])
        self.assertIn("opt-in", row["reason"])

    def test_not_installed_empty_period_and_success_differ(self):
        self.assertIn("not found", self.status()["reason"])
        path = write_python_db(self.home, [here(DAY - timedelta(days=9), DAY - timedelta(days=8))])
        self.assertIn("no activity in this period", self.status()["reason"])
        path.unlink()
        write_python_db(self.home, [here(at(9), at(10))])
        row = self.status()
        self.assertEqual((row["reason"], row["presence_hours"], row["days"]), ("", 1.0, 1))

    def test_a_broken_database_is_named_and_the_other_still_counts(self):
        (_data_dir(self.home, "aw-server") / "peewee-sqlite.v2.db").write_text("not a database")
        write_rust_db(self.home, [here(at(9), at(10))])
        row = self.status()
        self.assertIn("could not read aw-server/peewee-sqlite.v2.db", row["reason"])
        self.assertEqual(row["presence_hours"], 1.0)


class GapTests(TempHome):
    def gaps(self, events, sessions):
        write_python_db(self.home, events)
        return find_activity_gaps(self.collect(), sessions, local_tz=UTC)

    def test_only_time_outside_sessions_is_listed(self):
        report = self.gaps(
            [
                here(at(9), at(12)),
                window(at(9), at(10, 30), "Pages", "Offer"),
                window(at(10, 30), at(12), "Numbers", "Budget"),
            ],
            [(at(10), at(11))],
        )
        self.assertEqual([(b.start, b.end) for b in report.blocks], [(at(9), at(10)), (at(11), at(12))])
        self.assertEqual(report.blocks[0].apps, [("Pages", 3600.0)])
        self.assertEqual(report.blocks[1].titles, [("Budget", 3600.0)])
        self.assertEqual((report.total_hours, report.uncovered_hours), (3.0, 2.0))

    def test_short_pause_is_bridged_but_not_counted(self):
        report = self.gaps([here(at(9), at(9, 20)), here(at(9, 24), at(9, 40))], [])
        self.assertEqual([(b.start, b.end) for b in report.blocks], [(at(9), at(9, 40))])
        self.assertEqual(report.blocks[0].active_seconds, 36 * 60)

    def test_a_session_in_the_pause_splits_the_block(self):
        report = self.gaps([here(at(9), at(10))], [(at(9, 30), at(9, 32))])
        self.assertEqual(len(report.blocks), 2)

    def test_short_block_counts_but_is_not_listed(self):
        report = self.gaps([here(at(9), at(9, 5))], [])
        self.assertEqual(report.blocks, [])
        self.assertAlmostEqual(report.uncovered_hours, 5 / 60)

    def test_block_over_midnight_is_two_days(self):
        write_python_db(self.home, [here(at(23), at(25))])
        activity = self.collect(end=DAY + timedelta(days=2))
        report = find_activity_gaps(activity, [], local_tz=UTC)
        self.assertEqual([b.day for b in report.blocks], ["2026-03-10", "2026-03-11"])


class ReportTests(TempHome):
    def payload(self, mode):
        config = self.home / "projects.json"
        config.write_text(json.dumps({"projects": [{"name": "alpha", "match_terms": ["alpha"]}]}))
        worklog = self.home / "TIMELOG.md"
        worklog.write_text(
            "# TIMELOG\n\n## 2026-03-10 09:00\n- alpha: draft\n\n## 2026-03-10 09:10\n- alpha: review\n"
        )
        options = {
            "worklog": str(worklog),
            "screen_time": "off",
            "github_source": "off",
            "chrome_source": "off",
            "mail_source": "off",
            "quiet": True,
            "activitywatch_source": mode,
        }
        with patch.object(report_service, "HOME", self.home), patch.dict(
            "os.environ", {"GITTAN_HOME": str(self.home / "gittan")}
        ):
            return run_report_payload(str(config), "2026-03-10", "2026-03-10", options)

    def test_hours_and_projects_are_the_same_with_the_source_on(self):
        local = datetime(2026, 3, 10, 9, tzinfo=report_service.LOCAL_TZ).astimezone(UTC)
        write_python_db(
            self.home,
            [
                here(local, local + timedelta(hours=3)),
                window(local, local + timedelta(hours=3), "Pages", "alpha offer"),
            ],
        )
        off, on = self.payload("off"), self.payload("on")
        self.assertNotIn("activity_gaps", off)
        for key in ("totals", "projects", "days"):
            self.assertEqual(off[key], on[key], key)
        self.assertGreater(on["totals"]["hours_estimated"], 0)
        self.assertEqual(on["activity_gaps"]["total_hours"], 3.0)
        # The session counts 15 minutes from 09:00, so the rest is outside it.
        self.assertEqual(on["activity_gaps"]["uncovered_hours"], 2.75)
        self.assertEqual(on["activity_gaps"]["blocks"][0]["apps"], [{"app": "Pages", "minutes": 165.0}])
        self.assertEqual(get_source_role(ACTIVITYWATCH_SOURCE), COVERAGE_COMPARATOR)


class TerminalTests(TempHome):
    def shown(self, status, gaps):
        console = Console(file=io.StringIO(), width=120)
        print_activity_gaps(
            console,
            SimpleNamespace(collector_status={ACTIVITYWATCH_SOURCE: status}, activity_gaps=gaps),
        )
        return console.file.getvalue()

    def test_silent_when_off_and_honest_when_on(self):
        self.assertEqual(self.shown({"enabled": False, "reason": "off"}, ActivityGapReport()), "")
        self.assertIn(
            "database not found",
            self.shown({"enabled": True, "reason": "database not found"}, ActivityGapReport()),
        )

    def test_lists_apps_and_keeps_brackets_in_titles(self):
        write_python_db(
            self.home, [here(at(9), at(10)), window(at(9), at(10), "Pages", "[bold]Offer[/x]")]
        )
        out = self.shown(
            {"enabled": True, "reason": ""},
            find_activity_gaps(self.collect(), [], local_tz=UTC),
        )
        self.assertIn("2026-03-10 09:00-10:00", out)
        self.assertIn("Pages 60m · [bold]Offer[/x]", out)
        self.assertIn("not billable", out)


class DoctorTests(TempHome):
    def row(self, now):
        return activitywatch_doctor_row(self.home, now=now)

    def test_not_installed_is_not_a_warning(self):
        self.assertEqual(self.row(at(12))[0], "na")

    def test_fresh_then_stale_in_both_formats(self):
        for write in (write_python_db, write_rust_db):
            with self.subTest(write.__name__), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                write(home, [here(at(9), at(10)), window(at(9), at(10), "Pages", "Secret title")])
                self.assertEqual(activitywatch_doctor_row(home, now=at(12))[0], "ok")
                status, detail = activitywatch_doctor_row(home, now=at(12) + timedelta(days=5))
                self.assertEqual(status, "warn")
                self.assertIn("Stopped recording", detail)
                self.assertIn("5 days ago", detail)
                self.assertNotIn("Secret", detail)

    def test_old_database_beside_a_fresh_one_is_fine(self):
        old = DAY - timedelta(days=90)
        write_python_db(self.home, [here(old, old + timedelta(hours=1))])
        write_rust_db(self.home, [here(at(9), at(10)), window(at(9), at(10), "Pages")])
        self.assertEqual(self.row(at(12))[0], "ok")

    def test_each_missing_stream_is_named(self):
        path = write_python_db(self.home, [here(at(9), at(10))])
        self.assertIn("Accessibility", self.row(at(12))[1])
        path.unlink()
        write_python_db(self.home, [window(at(9), at(10), "Pages")])
        self.assertIn("aw-watcher-afk", self.row(at(12))[1])

    def test_unreadable_database_warns(self):
        (_data_dir(self.home, "aw-server") / "peewee-sqlite.v2.db").write_text("not a database")
        status, detail = self.row(at(12))
        self.assertEqual(status, "warn")
        self.assertIn("Could not read", detail)


if __name__ == "__main__":
    unittest.main()
