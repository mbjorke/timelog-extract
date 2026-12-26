"""Safari collector_status, doctor row, and source-label contract tests."""

from __future__ import annotations

import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from safari_test_support import insert_visit, make_event, safari_home

from collectors.safari import collect_safari, safari_source_enabled
from core.collector_registry import build_collector_specs
from core.doctor_collector_rows import add_collector_doctor_rows
from core.doctor_json import fix_for
from core.doctor_table_checks import DoctorCheckStyle
from core.pipeline import collect_all_events
from core.sources import SOURCE_ORDER, get_source_role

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
    add_collector_doctor_rows(_CaptureTable(), home, style, codec_blocked=[])
    return captured


def _registry_args(**kwargs):
    values = dict(
        chrome_source="off",
        chrome_collapse_minutes=12,
        safari_source="auto",
        safari_history=None,
        mail_source="off",
        github_source="off",
        github_user=None,
        toggl_source="off",
        toggl_api_token=None,
        calendar_source="off",
        email=None,
    )
    values.update(kwargs)
    return SimpleNamespace(**values)


def _build_specs(*, safari_enabled, safari_reason, collect_safari_fn=None):
    return build_collector_specs(
        _registry_args(),
        Path("TIMELOG.md"),
        chrome_history_exists=False,
        safari_enabled=safari_enabled,
        safari_reason=safari_reason,
        lovable_desktop_history_exists=False,
        mail_root=None,
        mail_msg="mail unavailable",
        collect_claude_code=lambda *_: [],
        collect_claude_desktop=lambda *_: [],
        collect_claude_desktop_code=lambda *_: [],
        collect_claude_ai_urls=lambda *_: [],
        collect_gemini_web_urls=lambda *_: [],
        collect_chrome=lambda *_: [],
        collect_safari=collect_safari_fn or (lambda *_: []),
        collect_lovable_desktop=lambda *_: [],
        collect_gemini_cli=lambda *_: [],
        collect_copilot_cli=lambda *_: [],
        collect_cursor=lambda *_: [],
        collect_antigravity=lambda *_: [],
        collect_windsurf=lambda *_: [],
        collect_vscode=lambda *_: [],
        collect_cursor_checkpoints=lambda *_: [],
        collect_codex_ide=lambda *_: [],
        collect_apple_mail=lambda *_: [],
        collect_worklog=lambda *_: [],
        collect_github=lambda *_: [],
        collect_toggl=lambda *_: [],
        collect_calendar=lambda *_: [],
        collect_zed=lambda *_: [],
        collect_conductor=lambda *_: [],
    )


class SafariRegistryStatusTests(unittest.TestCase):
    def test_disabled_by_setting(self):
        specs = _build_specs(safari_enabled=False, safari_reason="Consent/source setting disabled")
        safari = next(spec for spec in specs if spec.name == "Safari")
        self.assertFalse(safari.enabled)
        self.assertEqual(safari.reason, "Consent/source setting disabled")

    def test_missing_prereq_reason(self):
        specs = _build_specs(
            safari_enabled=False, safari_reason="Safari history database not found"
        )
        safari = next(spec for spec in specs if spec.name == "Safari")
        self.assertFalse(safari.enabled)
        self.assertEqual(safari.reason, "Safari history database not found")

    def test_source_order_and_role(self):
        self.assertIn("Safari", SOURCE_ORDER)
        self.assertEqual(get_source_role("Safari"), "passive_context")
        self.assertEqual(get_source_role("safari"), "passive_context")


class SafariPipelineStatusTests(unittest.TestCase):
    def _run(self, home: Path, args, collect_safari_fn):
        def _empty(*_a, **_k):
            return []

        return collect_all_events(
            [{"name": "project-alpha", "match_terms": ["alpha"]}],
            datetime(2026, 4, 10, tzinfo=timezone.utc),
            datetime(2026, 4, 11, tzinfo=timezone.utc),
            args,
            Path("TIMELOG.md"),
            home=home,
            chrome_history_path_fn=lambda _home: [],
            detect_mail_root_fn=lambda _home: (None, "mail unavailable"),
            safari_source_enabled_fn=safari_source_enabled,
            build_collector_specs_fn=build_collector_specs,
            collect_claude_code=_empty,
            collect_claude_desktop=_empty,
            collect_claude_desktop_code=_empty,
            collect_claude_ai_urls=_empty,
            collect_gemini_web_urls=_empty,
            collect_chrome=_empty,
            collect_safari=collect_safari_fn,
            collect_lovable_desktop=_empty,
            collect_gemini_cli=_empty,
            collect_copilot_cli=_empty,
            collect_cursor=_empty,
            collect_antigravity=_empty,
            collect_windsurf=_empty,
            collect_vscode=_empty,
            collect_cursor_checkpoints=_empty,
            collect_codex_ide=_empty,
            collect_apple_mail=_empty,
            collect_worklog=_empty,
            collect_github=_empty,
            collect_toggl=_empty,
            collect_calendar=_empty,
            collect_zed=_empty,
            collect_conductor=_empty,
        )

    def test_enabled_with_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db = safari_home(home)
            insert_visit(
                db,
                "https://alpha.example.test/",
                "Alpha",
                datetime(2026, 4, 10, 10, 0, tzinfo=timezone.utc),
            )
            args = _registry_args(safari_source="on", quiet=True)

            def _collect(profiles, start, end, collapse_minutes=0):
                return collect_safari(
                    profiles,
                    start,
                    end,
                    collapse_minutes,
                    home,
                    lambda text, _p: "project-alpha",
                    make_event,
                )

            events, status = self._run(home, args, _collect)
        self.assertTrue(status["Safari"]["enabled"])
        self.assertEqual(status["Safari"]["events"], 1)
        self.assertEqual(events[0]["source"], "Safari")

    def test_enabled_zero_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            args = _registry_args(safari_source="on", quiet=True)
            _events, status = self._run(home, args, lambda *_a, **_k: [])
        self.assertTrue(status["Safari"]["enabled"])
        self.assertEqual(status["Safari"]["events"], 0)

    def test_off_does_not_run_collector(self):
        called = {"n": 0}

        def _collect(*_a, **_k):
            called["n"] += 1
            return []


        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            args = _registry_args(safari_source="off", quiet=True)
            _events, status = self._run(home, args, _collect)
        self.assertEqual(called["n"], 0)
        self.assertFalse(status["Safari"]["enabled"])
        self.assertEqual(status["Safari"]["reason"], "Consent/source setting disabled")

    def test_collector_error_is_failed(self):
        def _boom(*_a, **_k):
            raise RuntimeError("Full Disk Access required")


        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            args = _registry_args(safari_source="on", quiet=True)
            _events, status = self._run(home, args, _boom)
        self.assertTrue(status["Safari"].get("failed"))
        self.assertIn("Full Disk Access required", status["Safari"]["reason"])


class SafariDoctorTests(unittest.TestCase):
    def test_linux_empty_home_reports_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.safari.sys.platform", "linux"):
                rows = {label: _plain(detail) for label, _, detail in _capture_rows(Path(tmp))}
        self.assertIn("Safari", rows)
        self.assertEqual(rows["Safari"], "Safari history is only available on macOS")

    def test_fixture_db_is_probed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            rows = {label: (status, _plain(detail)) for label, status, detail in _capture_rows(home)}
        self.assertEqual(rows["Safari"][0], "OK")
        self.assertIn("DB query successful", rows["Safari"][1])

    def test_permission_row_and_json_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            safari_home(home)
            with patch(
                "collectors.safari.detect_safari_history",
                return_value=(None, "Full Disk Access required"),
            ):
                captured = []

                class _Table:
                    def add_row(self, source, status, detail):
                        captured.append((source, status, detail))

                style = DoctorCheckStyle(
                    ok_icon="OK", warn_icon="WARN", fail_icon="FAIL", style_muted="dim"
                )
                add_collector_doctor_rows(
                    _Table(),
                    home,
                    style,
                    codec_blocked=[],
                    fail_icon="FAIL",
                    ok_icon="OK",
                    warn_icon="WARN",
                    na_icon="NA",
                )
        safari = next(row for row in captured if row[0] == "Safari")
        self.assertEqual(safari[1], "FAIL")
        self.assertIn("Full Disk Access required", _plain(safari[2]))
        with patch("core.doctor_json.sys.platform", "darwin"):  # Full Disk Access is a Mac setting
            fix = fix_for("Safari", "fail", "Full Disk Access required")
        self.assertEqual(fix["key"], "full_disk_access")
        self.assertIn("Full Disk Access", fix["text"])
