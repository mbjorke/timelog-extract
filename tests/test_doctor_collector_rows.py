"""Tests for SOURCE_ORDER-aligned doctor collector rows."""

from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core.chrome_epoch import CHROME_EPOCH_DELTA_US
from core.doctor_collector_rows import add_collector_doctor_rows
from core.doctor_table_checks import DoctorCheckStyle
from outputs.terminal_theme import NA_ICON, OK_ICON

_MARKUP_RE = re.compile(r"\[/??[^\]]+\]")


def _plain(text: str) -> str:
    return _MARKUP_RE.sub("", text)


def _capture_rows(home: Path) -> list[tuple[str, str, str]]:
    captured: list[tuple[str, str, str]] = []

    class _CaptureTable:
        def add_row(self, source: str, status: str, detail: str) -> None:
            captured.append((source, status, detail))

    style = DoctorCheckStyle(
        ok_icon="OK",
        warn_icon="WARN",
        fail_icon="FAIL",
        style_muted="dim",
    )
    codec_blocked: list[str] = []
    add_collector_doctor_rows(_CaptureTable(), home, style, codec_blocked=codec_blocked)
    return captured


class DoctorCollectorRowsTests(unittest.TestCase):
    def test_ai_ide_rows_precede_passive_and_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            rows = _capture_rows(home)
            labels = [label for label, _, _ in rows]

            self.assertLess(labels.index("Claude Code CLI"), labels.index("Apple Mail"))
            self.assertLess(labels.index("Zed"), labels.index("Apple Mail"))
            self.assertLess(labels.index("Apple Mail"), labels.index("Microsoft Teams"))
            self.assertLess(labels.index("Microsoft Teams"), labels.index("Screen Time"))
            self.assertLess(labels.index("Apple Mail"), labels.index("Screen Time"))
            self.assertLess(labels.index("Chrome"), labels.index("Safari"))
            self.assertLess(labels.index("Safari"), labels.index("Screen Time"))

    def test_missing_optional_sources_read_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = {
                label: _plain(detail)
                for label, _, detail in _capture_rows(Path(tmp))
            }
            self.assertEqual(rows["Zed"], "Not installed")
            self.assertEqual(rows["Conductor"], "Not installed")
            self.assertEqual(rows["Codex IDE"], "Not installed")
            self.assertEqual(rows["Gemini CLI"], "Not installed")
            self.assertEqual(rows["Claude Desktop"], "Not installed")
            self.assertEqual(rows["Figma"], "Not installed")
            self.assertEqual(rows["Microsoft Teams"], "Not installed")

    def test_broken_teams_history_is_not_reported_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            history = home / "Library" / "Application Support" / "Microsoft" / "Teams" / "History"
            history.parent.mkdir(parents=True)
            history.write_bytes(b"not a sqlite database")
            rows = {
                label: _plain(detail)
                for label, _, detail in _capture_rows(home)
            }
            self.assertEqual(rows["Microsoft Teams"], "History found but query failed")

    def test_new_teams_on_macos_says_how_to_turn_it_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "Applications" / "Microsoft Teams.app").mkdir(parents=True)
            rows = {label: (status, _plain(detail)) for label, status, detail in _capture_rows(home)}
        status, detail = rows["Microsoft Teams"]
        self.assertEqual(status, NA_ICON)
        self.assertIn("--teams-source on", detail)

    def _teams_row(self, *visits: tuple[datetime, str]) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            history = home / "Library" / "Application Support" / "Microsoft" / "Teams" / "History"
            history.parent.mkdir(parents=True)
            conn = sqlite3.connect(history)
            conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
            conn.execute("CREATE TABLE visits (url INTEGER, visit_time INTEGER)")
            for index, (when, url) in enumerate(visits, start=1):
                conn.execute("INSERT INTO urls VALUES (?, ?, 'Chat')", (index, url))
                conn.execute(
                    "INSERT INTO visits VALUES (?, ?)",
                    (index, int(when.timestamp() * 1_000_000) + CHROME_EPOCH_DELTA_US),
                )
            conn.commit()
            conn.close()
            return next((status, _plain(detail)) for label, status, detail in _capture_rows(home) if label == "Microsoft Teams")

    def test_teams_history_in_use_is_ok_with_its_last_visit(self):
        now = datetime.now(timezone.utc)
        status, detail = self._teams_row((now - timedelta(days=2), "https://teams.microsoft.com/v2/"))
        self.assertEqual(status, OK_ICON)
        self.assertIn(f"{(now - timedelta(days=2)).astimezone():%Y-%m-%d}", detail)

    def test_quiet_teams_history_is_not_green(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(days=190)
        # A newer page outside Teams is not read by the collector, so it must not count here.
        status, detail = self._teams_row(
            (old, "https://teams.microsoft.com/v2/"), (now, "https://login.microsoftonline.com/")
        )
        self.assertEqual(status, NA_ICON)
        self.assertIn(f"{old.astimezone():%Y-%m-%d}", detail)
        self.assertIn("does not see it", detail)

    def test_empty_teams_history_is_not_green(self):
        status, detail = self._teams_row()
        self.assertEqual(status, NA_ICON)
        self.assertIn("holds no Teams visits", detail)

    def test_web_url_sources_require_chrome_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = {
                label: _plain(detail)
                for label, _, detail in _capture_rows(Path(tmp))
            }
            self.assertEqual(rows["Claude.ai (web)"], "Requires Chrome History")
            self.assertEqual(rows["Gemini (web)"], "Requires Chrome History")
            self.assertEqual(rows["WordPress"], "Requires Chrome History")
            self.assertEqual(rows["Lovable (web)"], "Requires Chrome History")

    def test_web_url_sources_follow_chrome_db_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("core.doctor_collector_rows.sqlite_db_probe_ok", return_value=True) as probe:
                rows = {
                    label: _plain(detail)
                    for label, _, detail in _capture_rows(Path(tmp))
                }
            probe.assert_called()
            self.assertEqual(rows["Claude.ai (web)"], "Chrome History readable")
            self.assertEqual(rows["Gemini (web)"], "Chrome History readable")
            self.assertEqual(rows["WordPress"], "Chrome History readable")
            self.assertEqual(rows["Lovable (web)"], "Chrome History readable")

    def test_cursor_missing_reads_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = {
                label: _plain(detail)
                for label, _, detail in _capture_rows(Path(tmp))
            }
            self.assertEqual(rows["Cursor"], "Not installed")

    def test_zed_row_probe_when_db_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db_path = home / "threads.db"
            db_path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)

            with patch("core.doctor_collector_rows._find_zed_db", return_value=db_path):
                with patch("core.doctor_collector_rows.doctor_probe_sqlite") as probe:
                    _capture_rows(home)
                    probe.assert_called_once()
                    args = probe.call_args[0]
                    self.assertEqual(args[2], "Zed")

    def test_conductor_row_probe_when_db_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db_path = home / "conductor.db"
            db_path.write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)

            with patch(
                "core.doctor_collector_rows._find_conductor_db", return_value=db_path
            ):
                with patch("core.doctor_collector_rows.doctor_probe_sqlite") as probe:
                    _capture_rows(home)
                    conductor_calls = [
                        call for call in probe.call_args_list if call[0][2] == "Conductor"
                    ]
                    self.assertEqual(len(conductor_calls), 1)
                    self.assertEqual(conductor_calls[0][0][1], db_path)

    def test_new_sources_appear_in_doctor_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            labels = [label for label, _, _ in _capture_rows(Path(tmp))]
            for expected in (
                "Claude Desktop",
                "Cursor (agent)",
                "Codex IDE",
                "Gemini CLI",
                "Zed",
                "Conductor",
            ):
                self.assertIn(expected, labels)


if __name__ == "__main__":
    unittest.main()
