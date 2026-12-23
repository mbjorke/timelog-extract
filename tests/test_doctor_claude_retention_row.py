"""The doctor row about Claude Code deleting old chats."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rich.table import Table

from core.doctor_claude_retention_row import ROW_NAME, claude_cleanup_days
from core.doctor_collector_rows import add_collector_doctor_rows
from core.doctor_json import table_checks
from core.doctor_table_checks import DoctorCheckStyle
from outputs.terminal_theme import FAIL_ICON, OK_ICON, WARN_ICON


def _check(home: Path):
    table = Table()
    for column in ("Source", "Status", "Detail"):
        table.add_column(column)
    style = DoctorCheckStyle(ok_icon=OK_ICON, warn_icon=WARN_ICON, fail_icon=FAIL_ICON, style_muted="dim")
    add_collector_doctor_rows(table, home, style, codec_blocked=[])
    return next((c for c in table_checks(table) if c["name"] == ROW_NAME), None)


class ClaudeRetentionRowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def _settings(self, text: str) -> Path:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_no_row_without_claude_code(self):
        self.assertIsNone(_check(self.home))

    def test_default_warns_and_names_the_setting(self):
        (self.home / ".claude" / "projects").mkdir(parents=True)
        check = _check(self.home)
        self.assertEqual(check["status"], "warn")
        self.assertIn("after 30 days", check["detail"])
        self.assertEqual(check["fix"]["key"], "claude_retention")
        self.assertIn("cleanupPeriodDays", check["fix"]["text"])

    def test_long_enough_setting_is_ok(self):
        (self.home / ".claude" / "projects").mkdir(parents=True)
        self._settings(json.dumps({"cleanupPeriodDays": 365}))
        check = _check(self.home)
        self.assertEqual((check["status"], check["fix"]), ("ok", None))

    def test_broken_settings_mean_a_paused_clean_up(self):
        values = ("0", "true", '"365"', "NaN", "Infinity", "-Infinity", "1e309")
        for text in ("{not json", "[]", *(f'{{"cleanupPeriodDays": {value}}}' for value in values)):
            with self.subTest(text=text):
                self._settings(text)
                self.assertIsNone(claude_cleanup_days(self.home))
        (self.home / ".claude" / "projects").mkdir(parents=True)
        check = _check(self.home)
        self.assertEqual((check["status"], check["fix"]), ("ok", None))
        self.assertIn("paused", check["detail"])

    def test_missing_key_is_the_default_and_a_huge_number_is_kept(self):
        self._settings("{}")
        self.assertEqual(claude_cleanup_days(self.home), 30)
        self._settings('{"cleanupPeriodDays": 1' + "0" * 309 + "}")
        self.assertEqual(claude_cleanup_days(self.home), 10**309)

    def test_settings_file_is_left_alone(self):
        (self.home / ".claude" / "projects").mkdir(parents=True)
        path = self._settings('{"cleanupPeriodDays": 20}')
        self.assertIn("after 20 days", _check(self.home)["detail"])
        self.assertEqual(path.read_text(encoding="utf-8"), '{"cleanupPeriodDays": 20}')
        self.assertEqual([p.name for p in path.parent.iterdir() if p.is_file()], ["settings.json"])


if __name__ == "__main__":
    unittest.main()
