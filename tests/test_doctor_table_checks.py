"""Tests for doctor SQLite probe helpers."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.doctor_table_checks import DoctorCheckStyle, doctor_probe_sqlite, sqlite_db_probe_ok
from core.sqlite_backup import sqlite_db_check_detail


class DoctorTableChecksTests(unittest.TestCase):
    def test_sqlite_db_probe_ok_false_when_urls_table_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "history.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE other (id INTEGER)")
            conn.commit()
            conn.close()
            self.assertFalse(sqlite_db_probe_ok(db, table_name="urls"))

    def test_locked_live_db_is_read_from_copy(self):
        """A browser holding its history DB locked must not trip doctor (collector reads a copy)."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "History"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE urls (id INTEGER)")
            conn.commit()
            holder = sqlite3.connect(db, isolation_level=None)
            holder.execute("BEGIN EXCLUSIVE")
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0).execute(
                        "SELECT count(*) FROM urls"
                    ).fetchone()
                captured: list[tuple[str, str, str]] = []

                class _Table:
                    def add_row(self, source: str, status: str, detail: str) -> None:
                        captured.append((source, status, detail))

                style = DoctorCheckStyle(ok_icon="OK", warn_icon="WARN", fail_icon="FAIL", style_muted="dim")
                self.assertTrue(sqlite_db_probe_ok(db, table_name="urls"))
                self.assertTrue(doctor_probe_sqlite(_Table(), db, "Chrome", style))
                self.assertEqual(captured[0][1], "OK")
            finally:
                holder.execute("ROLLBACK")
                holder.close()
                conn.close()

    def test_lock_error_on_copy_is_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "History"
            sqlite3.connect(db).close()
            captured: list[tuple[str, str, str]] = []

            class _Table:
                def add_row(self, source: str, status: str, detail: str) -> None:
                    captured.append((source, status, detail))

            style = DoctorCheckStyle(ok_icon="OK", warn_icon="WARN", fail_icon="FAIL", style_muted="dim")
            with patch(
                "core.doctor_table_checks._sqlite_copy_query",
                side_effect=sqlite3.OperationalError("database is locked"),
            ):
                ok = doctor_probe_sqlite(_Table(), db, "Chrome", style)
            self.assertFalse(ok)
            self.assertEqual(captured[0][1], "WARN")
            self.assertIn("DB locked", captured[0][2])

    def test_wal_detail_read_from_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "wal.db"
            conn = sqlite3.connect(db)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE t (id INTEGER)")
            conn.commit()
            conn.close()
            self.assertEqual(sqlite_db_check_detail(db, base="DB OK"), "DB OK (WAL mode)")
            plain = Path(tmp) / "plain.db"
            sqlite3.connect(plain).execute("CREATE TABLE t (id INTEGER)").connection.commit()
            self.assertEqual(sqlite_db_check_detail(plain, base="DB OK"), "DB OK")

    def test_copy_failure_adds_probe_failed_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "live.db"
            db.write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)
            captured: list[tuple[str, str, str]] = []

            class _Table:
                def add_row(self, source: str, status: str, detail: str) -> None:
                    captured.append((source, status, detail))

            style = DoctorCheckStyle(ok_icon="OK", warn_icon="WARN", fail_icon="FAIL", style_muted="dim")
            with patch("core.sqlite_backup.shutil.copy2", side_effect=OSError("disk full")):
                ok = doctor_probe_sqlite(_Table(), db, "Zed", style)
            self.assertFalse(ok)
            self.assertIn("Probe failed", captured[0][2])


if __name__ == "__main__":
    unittest.main()
