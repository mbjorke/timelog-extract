"""Fixture tests for the Safari history collector (no live user data)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from safari_test_support import insert_visit, make_event, safari_home

from collectors.safari import (
    SAFARI_SOURCE,
    SAFARI_SOURCE_KEY,
    _safari_sqlite_snapshot,
    cocoa_to_utc,
    collect_safari,
    detect_safari_history,
    query_safari,
    safari_history_path,
    safari_source_enabled,
    utc_to_cocoa,
)

PROFILES = [{"name": "project-alpha", "match_terms": ["alpha"]}]
WINDOW_FROM = datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc)
WINDOW_TO = datetime(2026, 4, 11, 0, 0, tzinfo=timezone.utc)


class SafariTimestampTests(unittest.TestCase):
    def test_cocoa_epoch_is_2001(self):
        self.assertEqual(cocoa_to_utc(0), datetime(2001, 1, 1, tzinfo=timezone.utc))

    def test_round_trip_known_instant(self):
        ts = datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(cocoa_to_utc(utc_to_cocoa(ts)), ts)

    def test_source_key_and_label(self):
        self.assertEqual(SAFARI_SOURCE_KEY, "safari")
        self.assertEqual(SAFARI_SOURCE, "Safari")


class SafariCollectTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.home = Path(self.tmpdir.name)
        self.db_path = safari_home(self.home)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _collect(self, **kwargs):
        return collect_safari(
            kwargs.get("profiles", PROFILES),
            WINDOW_FROM,
            WINDOW_TO,
            kwargs.get("collapse_minutes", 0),
            self.home,
            classify_project=lambda text, _profiles: "project-alpha",
            make_event=make_event,
            include_all=kwargs.get("include_all", False),
            history_path=kwargs.get("history_path"),
            contains_url=kwargs.get("contains_url"),
        )

    def test_parses_visit_and_cocoa_timestamp(self):
        ts = datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://alpha.example.test/docs", "Alpha docs", ts)
        results = self._collect()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source"], "Safari")
        self.assertEqual(results[0]["timestamp"], ts)
        self.assertEqual(results[0]["timestamp"].tzinfo, timezone.utc)
        self.assertIn("Alpha docs", results[0]["detail"])
        self.assertEqual(results[0]["project"], "project-alpha")

    def test_date_window_excludes_outside_visits(self):
        insert_visit(
            self.db_path,
            "https://alpha.example.test/in",
            "Inside",
            datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc),
        )
        insert_visit(
            self.db_path,
            "https://alpha.example.test/before",
            "Before",
            datetime(2026, 4, 9, 23, 0, tzinfo=timezone.utc),
        )
        insert_visit(
            self.db_path,
            "https://alpha.example.test/after",
            "After",
            datetime(2026, 4, 11, 1, 0, tzinfo=timezone.utc),
        )
        results = self._collect()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["detail"], "Inside")

    def test_tracked_url_matches_without_title_keyword(self):
        insert_visit(
            self.db_path,
            "https://claude.ai/chat/abc123",
            "New chat",
            datetime(2026, 4, 10, 13, 0, tzinfo=timezone.utc),
        )
        results = self._collect(
            profiles=[{"name": "project-alpha", "match_terms": [], "tracked_urls": ["claude.ai/chat/abc123"]}]
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source"], "Safari")

    def test_safari_keeps_claude_and_gemini_visits(self):
        ts = datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://gemini.google.com/app/abc", "alpha gemini", ts)
        insert_visit(self.db_path, "https://claude.ai/chat/xyz", "alpha claude", ts)
        results = self._collect()
        details = {row["detail"] for row in results}
        self.assertEqual(details, {"alpha gemini", "alpha claude"})

    def test_wal_sidecar_visits_are_collected(self):
        ts = datetime(2026, 4, 10, 16, 0, tzinfo=timezone.utc)
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO history_items (url) VALUES (?)", ("https://alpha.example.test/wal",))
        item_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        from collectors.safari import utc_to_cocoa

        conn.execute(
            "INSERT INTO history_visits (history_item, visit_time, title) VALUES (?, ?, ?)",
            (item_id, utc_to_cocoa(ts), "WAL visit"),
        )
        conn.commit()
        try:
            self.assertTrue(Path(str(self.db_path) + "-wal").exists())
            results = self._collect()
        finally:
            conn.close()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["detail"], "WAL visit")

    def test_keyword_filter_matches_chrome(self):
        insert_visit(
            self.db_path,
            "https://other.example.test/",
            "Unrelated",
            datetime(2026, 4, 10, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(self._collect(), [])

    def test_override_history_path(self):
        override = Path(self.tmpdir.name) / "custom-History.db"
        safari_home(Path(self.tmpdir.name) / "other")
        from safari_test_support import make_safari_db

        make_safari_db(override)
        ts = datetime(2026, 4, 10, 11, 0, tzinfo=timezone.utc)
        insert_visit(override, "https://alpha.example.test/", "Override", ts)
        results = self._collect(history_path=override)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["detail"], "Override")

    def test_missing_db_raises(self):
        missing = self.home / "missing.db"
        with self.assertRaises(RuntimeError) as ctx:
            query_safari(missing, WINDOW_FROM, WINDOW_TO)
        self.assertIn("not found", str(ctx.exception).lower())

    def test_permission_denied_raises_full_disk_access(self):
        with patch("collectors.safari._safari_sqlite_snapshot", side_effect=PermissionError("denied")):
            with self.assertRaises(RuntimeError) as ctx:
                query_safari(self.db_path, WINDOW_FROM, WINDOW_TO)
        self.assertEqual(str(ctx.exception), "Full Disk Access required")

    def test_blocked_folder_says_full_disk_access(self):
        with patch.object(Path, "exists", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaises(RuntimeError) as ctx:
                query_safari(self.db_path, WINDOW_FROM, WINDOW_TO)
        self.assertEqual(str(ctx.exception), "Full Disk Access required")

    def test_raw_mode_honours_the_url_filter(self):
        ts = datetime(2026, 4, 10, 11, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://alpha.example.test/a", "Wanted", ts)
        insert_visit(self.db_path, "https://bank.example.test/b", "Other", ts)
        events = self._collect(include_all=True, contains_url="alpha.example")
        self.assertEqual(len(events), 1)
        self.assertIn("Wanted", events[0]["detail"])

    def test_locked_db_is_read_from_copy(self):
        ts = datetime(2026, 4, 10, 15, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://alpha.example.test/lock", "Locked", ts)
        holder = sqlite3.connect(self.db_path, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            rows = query_safari(self.db_path, WINDOW_FROM, WINDOW_TO)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "Locked")

    def test_unfinished_backup_does_not_damage_the_fallback_copy(self):
        ts = datetime(2026, 4, 10, 15, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://alpha.example.test/slow", "Slow", ts)
        copies = []

        def unfinished_backup(_source, dest, timeout_s=1.0):
            Path(dest).write_bytes(b"half written")
            Path(str(dest) + "-journal").write_bytes(b"journal still in use")
            copies.append(Path(dest))
            return False

        with patch("collectors.safari._backup_safari_db", side_effect=unfinished_backup):
            with _safari_sqlite_snapshot(self.db_path) as copy:
                self.assertNotEqual(Path(copy), copies[0])
                self.assertFalse(Path(copy + "-journal").exists())
            rows = query_safari(self.db_path, WINDOW_FROM, WINDOW_TO)
        self.assertEqual([row[2] for row in rows], ["Slow"])

    def test_mail_title_marked_private(self):
        insert_visit(
            self.db_path,
            "https://mail.example.test/inbox",
            "alpha invoice",
            datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc),
        )
        results = self._collect()
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].get("private_title"))


class SafariEnablementTests(unittest.TestCase):
    def test_off_reads_nothing(self):
        class Args:
            safari_source = "off"

        enabled, reason, path = safari_source_enabled(Args(), Path("/tmp"), platform="darwin")
        self.assertFalse(enabled)
        self.assertEqual(reason, "Consent/source setting disabled")
        self.assertIsNone(path)

    def test_non_macos_without_override(self):
        class Args:
            safari_source = "auto"
            safari_history = None

        with tempfile.TemporaryDirectory() as tmp:
            enabled, reason, _path = safari_source_enabled(Args(), Path(tmp), platform="linux")
        self.assertFalse(enabled)
        self.assertEqual(reason, "Safari history is only available on macOS")

    def test_auto_missing_db_on_macos(self):
        class Args:
            safari_source = "auto"
            safari_history = None

        with tempfile.TemporaryDirectory() as tmp:
            enabled, reason, _path = safari_source_enabled(Args(), Path(tmp), platform="darwin")
        self.assertTrue(enabled)
        self.assertEqual(reason, "Safari history database not found")

    def test_on_missing_db_stays_enabled_with_reason(self):
        class Args:
            safari_source = "on"
            safari_history = None

        with tempfile.TemporaryDirectory() as tmp:
            enabled, reason, _path = safari_source_enabled(Args(), Path(tmp), platform="darwin")
        self.assertTrue(enabled)
        self.assertEqual(reason, "Safari history database not found")

    def test_auto_enables_when_fixture_db_exists(self):
        class Args:
            safari_source = "auto"
            safari_history = None

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            enabled, reason, path = safari_source_enabled(Args(), home, platform="linux")
        self.assertTrue(enabled)
        self.assertIsNone(reason)
        self.assertTrue(str(path).endswith("History.db"))

    def test_detect_exists_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch("pathlib.Path.exists", side_effect=PermissionError("denied")):
                found, status = detect_safari_history(home, platform="darwin")
        self.assertIsNone(found)
        self.assertEqual(status, "Full Disk Access required")

    def test_detect_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = safari_home(home)
            with patch("collectors.safari.open", side_effect=PermissionError("denied")):
                found, status = detect_safari_history(home, platform="darwin")
        self.assertIsNone(found)
        self.assertEqual(status, "Full Disk Access required")
        self.assertTrue(path.name, "History.db")

    def test_env_override_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "History.db"
            override.write_bytes(b"x")
            with patch.dict(os.environ, {"GITTAN_SAFARI_HISTORY": str(override)}):
                self.assertEqual(safari_history_path(Path(tmp) / "unused"), override)
