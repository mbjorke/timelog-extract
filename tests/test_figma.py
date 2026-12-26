"""Fixture-based tests for the Figma collector. Never reads live user data."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from collectors import figma as fg
from core.collector_registry import build_collector_specs
from core.pipeline import _run_collector
from core.sources import DIRECT_WORK_EVIDENCE, FIGMA_SOURCE, FIGMA_SOURCE_ID, get_source_role

UTC = timezone.utc
WINDOW_FROM = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
WINDOW_TO = datetime(2026, 4, 1, 23, 59, tzinfo=UTC)


def _classify(text, _profiles):
    hay = (text or "").lower()
    if "checkout" in hay:
        return "project-alpha"
    return "Uncategorized"


def _make_event(source, ts, detail, project):
    return {"source": source, "timestamp": ts, "detail": detail, "project": project}


def _write_settings(home: Path, payload: dict, *, linux: bool = True) -> Path:
    if linux:
        path = home / ".config" / "Figma" / "settings.json"
    else:
        path = home / "Library" / "Application Support" / "Figma" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _recent_payload(**overrides):
    entry = {
        "title": "Checkout flow",
        "path": "https://www.figma.com/design/abc123XYZ/Checkout-flow",
        "lastModified": "2026-04-01T10:15:00Z",
    }
    entry.update(overrides)
    return {
        "userId": "should-never-be-read",
        "clientId": "secret-client",
        "sharedRecentlyClosedHistory": [entry],
        "windows": [
            {
                "tabs": [
                    {
                        "title": "Open board",
                        "path": "https://www.figma.com/file/open999/Open-board",
                    }
                ]
            }
        ],
    }


class FigmaSourceMetaTests(unittest.TestCase):
    def test_display_name_and_hive_key(self):
        self.assertEqual(FIGMA_SOURCE, "Figma")
        self.assertEqual(FIGMA_SOURCE_ID, "figma")
        self.assertEqual(fg.FIGMA_SOURCE, "Figma")

    def test_role_is_direct_work_evidence(self):
        self.assertEqual(get_source_role("Figma"), DIRECT_WORK_EVIDENCE)


class FigmaEnablementTests(unittest.TestCase):
    def test_auto_without_local_or_token_is_disabled(self):
        args = SimpleNamespace(figma_source="auto")
        with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
            enabled, reason = fg.figma_source_enabled(args, local_ready=False)
        self.assertFalse(enabled)
        self.assertIn("FIGMA_TOKEN", reason or "")
        self.assertIn("Figma Desktop", reason or "")

    def test_auto_with_local_settings_is_enabled(self):
        args = SimpleNamespace(figma_source="auto")
        with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
            enabled, reason = fg.figma_source_enabled(args, local_ready=True)
        self.assertTrue(enabled)
        self.assertIsNone(reason)

    def test_auto_with_token_is_enabled(self):
        args = SimpleNamespace(figma_source="auto")
        with patch.dict("os.environ", {"FIGMA_TOKEN": "figd_test_token"}, clear=False):
            enabled, reason = fg.figma_source_enabled(args, local_ready=False)
        self.assertTrue(enabled)
        self.assertIsNone(reason)

    def test_off_is_disabled_even_with_token(self):
        args = SimpleNamespace(figma_source="off")
        with patch.dict("os.environ", {"FIGMA_TOKEN": "figd_test_token"}, clear=False):
            enabled, reason = fg.figma_source_enabled(args, local_ready=True)
        self.assertFalse(enabled)
        self.assertIn("off", reason or "")

    def test_on_without_prereqs_is_disabled(self):
        args = SimpleNamespace(figma_source="on")
        with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
            enabled, reason = fg.figma_source_enabled(args, local_ready=False)
        self.assertFalse(enabled)
        self.assertIn("missing", (reason or "").lower())

    def test_invalid_mode_is_rejected(self):
        enabled, reason = fg.figma_source_enabled(
            SimpleNamespace(figma_source="maybe"), local_ready=True
        )
        self.assertFalse(enabled)
        self.assertIn("maybe", reason or "")


class FigmaLocalCollectTests(unittest.TestCase):
    def test_recent_file_in_window_becomes_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_settings(home, _recent_payload())
            with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["source"], "Figma")
        self.assertIn("Checkout flow", event["detail"])
        self.assertEqual(event["project"], "project-alpha")
        self.assertEqual(event["figma_file_key"], "abc123XYZ")
        self.assertNotIn("should-never-be-read", json.dumps(event, default=str))
        self.assertNotIn("secret-client", json.dumps(event, default=str))

    def test_date_window_excludes_older_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_settings(home, _recent_payload(lastModified="2026-03-01T10:15:00Z"))
            with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(events, [])

    def test_open_tabs_without_timestamps_do_not_invent_now(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            payload = {
                "windows": [
                    {
                        "tabs": [
                            {
                                "title": "Open board",
                                "path": "https://www.figma.com/file/open999/Open-board",
                            }
                        ]
                    }
                ]
            }
            _write_settings(home, payload)
            with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(events, [])

    def test_macos_settings_path_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_settings(home, _recent_payload(), linux=False)
            path, status = fg.detect_figma_settings(home)
            self.assertIsNotNone(path)
            self.assertEqual(status, "Readable")
            with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(len(events), 1)

    def test_missing_install_returns_no_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path, status = fg.detect_figma_settings(home)
            self.assertIsNone(path)
            self.assertEqual(status, "Not installed")
            with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(events, [])

    def test_unreadable_settings_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = _write_settings(home, _recent_payload())
            path.chmod(0)
            try:
                detected, status = fg.detect_figma_settings(home)
                if detected is None and status == "No read access":
                    with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
                        with self.assertRaises(RuntimeError):
                            fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
                else:
                    # Root in some CI images can still read mode 000 files.
                    self.assertTrue(path.exists())
            finally:
                path.chmod(0o644)


class FigmaApiCollectTests(unittest.TestCase):
    def test_versions_in_window_become_events(self):
        def fake_request(token, path, query=None):
            self.assertEqual(token, "figd_test_token")
            if path == "/v1/me":
                return {"id": "user-1", "email": "hidden@example.test"}
            if path == "/v1/files/abc123XYZ/versions":
                return {
                    "versions": [
                        {
                            "id": "v2",
                            "created_at": "2026-04-01T11:00:00Z",
                            "label": "Button pass",
                            "description": "do not copy this note",
                            "user": {"id": "user-1", "handle": "designer"},
                        },
                        {
                            "id": "v1",
                            "created_at": "2026-03-01T11:00:00Z",
                            "label": "Old",
                            "user": {"id": "user-1"},
                        },
                    ]
                }
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            args = SimpleNamespace(figma_source="auto", figma_file_keys="abc123XYZ")
            with patch.dict(
                "os.environ", {"FIGMA_TOKEN": "figd_test_token"}, clear=False
            ), patch.object(fg, "_figma_request", side_effect=fake_request):
                events = fg.collect_figma(
                    [], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event, args=args
                )
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["source"], "Figma")
        self.assertIn("Button pass", event["detail"])
        self.assertEqual(event["figma_file_key"], "abc123XYZ")
        blob = json.dumps(event, default=str)
        self.assertNotIn("figd_test_token", blob)
        self.assertNotIn("hidden@example.test", blob)
        self.assertNotIn("do not copy this note", blob)

    def test_other_users_versions_are_skipped(self):
        def fake_request(token, path, query=None):
            if path == "/v1/me":
                return {"id": "user-1"}
            if path.endswith("/versions"):
                return {
                    "versions": [
                        {
                            "id": "v9",
                            "created_at": "2026-04-01T12:00:00Z",
                            "label": "Someone else",
                            "user": {"id": "user-2"},
                        }
                    ]
                }
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            args = SimpleNamespace(figma_file_keys="abc123XYZ")
            with patch.dict(
                "os.environ", {"FIGMA_TOKEN": "figd_test_token"}, clear=False
            ), patch.object(fg, "_figma_request", side_effect=fake_request):
                events = fg.collect_figma(
                    [], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event, args=args
                )
        self.assertEqual(events, [])

    def test_api_http_error_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            args = SimpleNamespace(figma_file_keys="abc123XYZ")
            with patch.dict(
                "os.environ", {"FIGMA_TOKEN": "figd_test_token"}, clear=False
            ), patch.object(
                fg, "_figma_request", side_effect=RuntimeError("Figma HTTP 403: Forbidden")
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    fg.collect_figma(
                        [], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event, args=args
                    )
        self.assertIn("403", str(ctx.exception))

    def test_token_without_file_keys_notes_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.dict(
                "os.environ",
                {"FIGMA_TOKEN": "figd_test_token", "FIGMA_FILE_KEYS": "", "FIGMA_TEAM_ID": ""},
                clear=False,
            ), patch.object(fg, "_figma_request", return_value={"id": "user-1"}):
                events = fg.collect_figma([], WINDOW_FROM, WINDOW_TO, home, _classify, _make_event)
        self.assertEqual(list(events), [])
        self.assertIn("FIGMA_FILE_KEYS", getattr(events, "note", ""))


class FigmaCollectorStatusTests(unittest.TestCase):
    def test_failed_collector_status(self):
        spec = SimpleNamespace(
            collector=lambda *_: (_ for _ in ()).throw(RuntimeError("Figma HTTP 403: Forbidden")),
            reason=None,
        )
        events, status = _run_collector(spec, [], WINDOW_FROM, WINDOW_TO)
        self.assertEqual(events, [])
        self.assertFalse(status["enabled"])
        self.assertTrue(status["failed"])
        self.assertIn("collector error", status["reason"])
        self.assertEqual(status["events"], 0)

    def test_enabled_zero_events_status(self):
        spec = SimpleNamespace(collector=lambda *_: [], reason=None)
        events, status = _run_collector(spec, [], WINDOW_FROM, WINDOW_TO)
        self.assertEqual(events, [])
        self.assertTrue(status["enabled"])
        self.assertEqual(status["events"], 0)

    def test_registry_includes_figma_when_wired(self):
        class Args:
            chrome_source = "on"
            mail_source = "off"
            github_source = "off"
            github_user = None
            chrome_collapse_minutes = 12
            toggl_source = "off"
            toggl_api_token = None
            calendar_source = "off"
            figma_source = "auto"
            email = None

        with patch.dict("os.environ", {"FIGMA_TOKEN": "", "TOGGL_API_TOKEN": ""}, clear=False):
            specs = build_collector_specs(
                Args(),
                Path("TIMELOG.md"),
                chrome_history_exists=False,
                lovable_desktop_history_exists=False,
                mail_root=None,
                mail_msg="mail unavailable",
                collect_claude_code=lambda *_: [],
                collect_claude_desktop=lambda *_: [],
                collect_claude_desktop_code=lambda *_: [],
                collect_claude_ai_urls=lambda *_: [],
                collect_gemini_web_urls=lambda *_: [],
                collect_chrome=lambda *_: [],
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
                collect_figma=lambda *_: [],
                figma_local_ready=False,
            )
        figma = next(spec for spec in specs if spec.name == "Figma")
        self.assertFalse(figma.enabled)
        self.assertIn("FIGMA_TOKEN", figma.reason or "")


class FigmaHttpsGuardTests(unittest.TestCase):
    def test_request_rejects_http_base(self):
        with patch.object(fg, "FIGMA_API_BASE", "http://insecure.example.test"):
            with self.assertRaises(ValueError) as ctx:
                fg._figma_request("tok", "/v1/me")
        self.assertIn("HTTPS", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
