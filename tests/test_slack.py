"""Fixture-based tests for the Slack collector, status, doctor, and labels."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from collectors import slack as slack_collector
from core.collector_registry import build_collector_specs
from core.connection_check import handle_connection_check
from core.doctor_source_rows import add_slack_doctor_row
from core.events import make_event as core_make_event
from core.pipeline import collect_all_events
from core.sources import (
    PASSIVE_CONTEXT,
    SLACK_SOURCE,
    SLACK_SOURCE_KEY,
    SOURCE_ORDER,
    canonical_source_name,
    get_source_role,
)
from outputs.terminal_theme import NA_ICON, OK_ICON

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "slack_search_messages.json"
PROFILES = [{"name": "project-alpha", "match_terms": ["project-alpha"]}]
WINDOW_FROM = datetime(2026, 4, 8, 12, 0, tzinfo=timezone.utc)
WINDOW_TO = datetime(2026, 4, 8, 14, 0, tzinfo=timezone.utc)
TOKEN = "xoxp-" + "a" * 24


def _make_event(source, ts, detail, project):
    return core_make_event(source, ts, detail, project, "Uncategorized")


def _classify(text, profiles, fallback="Uncategorized"):
    lowered = (text or "").lower()
    for profile in profiles:
        for term in profile.get("match_terms", []):
            if term.lower() in lowered:
                return profile["name"]
    return fallback


def _load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _mock_urlopen(payload: dict):
    inner = MagicMock()
    inner.read.return_value = json.dumps(payload).encode("utf-8")
    response = MagicMock()
    response.__enter__.return_value = inner
    response.__exit__.return_value = None
    return response


def _registry_args(**overrides):
    values = dict(
        chrome_source="on",
        chrome_collapse_minutes=12,
        mail_source="off",
        github_source="off",
        github_user=None,
        toggl_source="off",
        toggl_api_token=None,
        slack_source="auto",
        calendar_source="off",
        email=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _specs(args, collect_slack=lambda *_: []):
    return build_collector_specs(
        args,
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
        collect_slack=collect_slack,
        collect_zed=lambda *_: [],
        collect_conductor=lambda *_: [],
    )


def _pipeline_kwargs(collect_slack):
    def dummy(*_args):
        return []

    return dict(
        home=Path("/tmp"),
        chrome_history_path_fn=lambda _home: None,
        detect_mail_root_fn=lambda _home: (None, "mail unavailable"),
        build_collector_specs_fn=build_collector_specs,
        collect_claude_code=dummy,
        collect_claude_desktop=dummy,
        collect_claude_desktop_code=dummy,
        collect_claude_ai_urls=dummy,
        collect_gemini_web_urls=dummy,
        collect_chrome=dummy,
        collect_lovable_desktop=dummy,
        collect_gemini_cli=dummy,
        collect_copilot_cli=dummy,
        collect_cursor=dummy,
        collect_antigravity=dummy,
        collect_windsurf=dummy,
        collect_vscode=dummy,
        collect_cursor_checkpoints=dummy,
        collect_codex_ide=dummy,
        collect_apple_mail=dummy,
        collect_worklog=dummy,
        collect_github=dummy,
        collect_toggl=dummy,
        collect_calendar=dummy,
        collect_slack=collect_slack,
        collect_zed=dummy,
        collect_conductor=dummy,
    )


class SlackSourceLabelTests(unittest.TestCase):
    def test_canonical_key_maps_to_display_name(self):
        self.assertEqual(SLACK_SOURCE_KEY, "slack")
        self.assertEqual(canonical_source_name("slack"), "Slack")
        self.assertEqual(SLACK_SOURCE, "Slack")
        self.assertIn(SLACK_SOURCE, SOURCE_ORDER)
        self.assertEqual(get_source_role("slack"), PASSIVE_CONTEXT)
        self.assertEqual(get_source_role("Slack"), PASSIVE_CONTEXT)


class SlackEnablementTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("core.integration_keys.stored_value", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_auto_without_token_is_disabled(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""}, clear=False):
            enabled, reason = slack_collector.slack_source_enabled(_registry_args())
        self.assertFalse(enabled)
        self.assertIn("token", (reason or "").lower())

    def test_auto_with_token_is_enabled(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            enabled, reason = slack_collector.slack_source_enabled(_registry_args())
        self.assertTrue(enabled)
        self.assertIsNone(reason)

    def test_off_is_disabled_even_with_token(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            enabled, reason = slack_collector.slack_source_enabled(
                _registry_args(slack_source="off")
            )
        self.assertFalse(enabled)
        self.assertIn("off", (reason or "").lower())

    def test_on_without_token_is_disabled(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""}, clear=False):
            enabled, reason = slack_collector.slack_source_enabled(
                _registry_args(slack_source="on")
            )
        self.assertFalse(enabled)
        self.assertIn("token", (reason or "").lower())

    def test_invalid_mode_is_rejected(self):
        enabled, reason = slack_collector.slack_source_enabled(_registry_args(slack_source="maybe"))
        self.assertFalse(enabled)
        self.assertIn("invalid", (reason or "").lower())

    def test_registry_auto_without_token_disables_slack(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""}, clear=False):
            specs = _specs(_registry_args())
        slack = next(spec for spec in specs if spec.name == "Slack")
        self.assertFalse(slack.enabled)
        self.assertIn("token", (slack.reason or "").lower())

    def test_registry_auto_with_token_enables_slack(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            specs = _specs(_registry_args())
        slack = next(spec for spec in specs if spec.name == "Slack")
        self.assertTrue(slack.enabled)
        self.assertIsNone(slack.reason)


class SlackCollectTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("core.integration_keys.stored_value", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("collectors.slack.urlopen")
    def test_collects_in_window_messages_without_bodies(self, mock_urlopen):
        mock_urlopen.return_value = _mock_urlopen(_load_fixture())
        events = slack_collector.collect_user_messages(
            PROFILES,
            WINDOW_FROM,
            WINDOW_TO,
            token=TOKEN,
            classify_project=lambda text, profiles: _classify(text, profiles),
            make_event=_make_event,
        )
        self.assertEqual(len(events), 3)
        self.assertTrue(all(event["source"] == "Slack" for event in events))
        blob = json.dumps(
            [
                {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in event.items()}
                for event in events
            ]
        )
        self.assertNotIn("SECRET_BODY", blob)
        self.assertNotIn("SECRET_THREAD", blob)
        self.assertNotIn("SECRET_DM", blob)
        self.assertNotIn(TOKEN, blob)
        details = [event["detail"] for event in events]
        self.assertTrue(any("posted in #project-alpha" in detail for detail in details))
        self.assertTrue(any("replied in a thread" in detail for detail in details))
        self.assertTrue(any("direct message" in detail for detail in details))
        self.assertFalse(any("other-person" in detail for detail in details))
        classified = [event for event in events if event["project"] == "project-alpha"]
        self.assertGreaterEqual(len(classified), 2)
        self.assertEqual(events[0]["_slack_channel_id"], "C_ALPHA")
        self.assertEqual(events[0]["source_provenance"]["slack_channel_id"], "C_ALPHA")
        self.assertEqual(events[0]["source_provenance"]["slack_team"], "T_TEAM")

    @patch("collectors.slack.urlopen")
    def test_date_window_drops_outside_messages(self, mock_urlopen):
        mock_urlopen.return_value = _mock_urlopen(_load_fixture())
        events = slack_collector.collect_user_messages(
            PROFILES,
            WINDOW_FROM,
            WINDOW_TO,
            token=TOKEN,
            classify_project=lambda text, profiles: _classify(text, profiles),
            make_event=_make_event,
        )
        stamps = [event["timestamp"] for event in events]
        self.assertTrue(all(WINDOW_FROM <= ts <= WINDOW_TO for ts in stamps))
        self.assertNotIn("1775646000.000200", [event.get("_slack_ts") for event in events])

    @patch("collectors.slack.urlopen")
    def test_api_error_raises_for_collector_status(self, mock_urlopen):
        mock_urlopen.return_value = _mock_urlopen({"ok": False, "error": "invalid_auth"})
        with self.assertRaises(RuntimeError) as raised:
            slack_collector.collect_user_messages(
                PROFILES,
                WINDOW_FROM,
                WINDOW_TO,
                token=TOKEN,
                classify_project=lambda text, profiles: _classify(text, profiles),
                make_event=_make_event,
            )
        self.assertIn("invalid_auth", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_malformed_token_is_refused_without_showing_it(self):
        for bad in (TOKEN + "\nX-Extra: 1", TOKEN + " ", TOKEN + "\u00e5"):
            with self.subTest(bad=repr(bad)):
                _events, status = collect_all_events(
                    PROFILES,
                    WINDOW_FROM,
                    WINDOW_TO,
                    _registry_args(slack_source="on", slack_token=TOKEN),
                    Path("/tmp/worklog"),
                    **_pipeline_kwargs(
                        lambda profiles, dt_from, dt_to: slack_collector.collect_user_messages(
                            profiles,
                            dt_from,
                            dt_to,
                            token=bad,
                            classify_project=_classify,
                            make_event=_make_event,
                        )
                    ),
                )
                self.assertTrue(status["Slack"]["failed"])
                self.assertIn("not allowed", status["Slack"]["reason"])
                self.assertNotIn(TOKEN, json.dumps(status))

    def test_direct_messages_stay_unnamed_when_slack_leaves_out_the_flag(self):
        for channel, label in (
            ({"id": "D012ABCDEF", "name": "other-person"}, "direct message"),
            ({"id": "X1", "name": "U012ABCDEF"}, "direct message"),
            ({"id": "G1", "name": "mpdm-anna--ben-1"}, "group message"),
            ({"id": "C1", "name": "ux-design"}, "#ux-design"),
        ):
            self.assertEqual(slack_collector.channel_label(channel), label)

    @patch("collectors.slack.urlopen")
    def test_page_limit_reports_truncation(self, mock_urlopen):
        payload = _load_fixture()
        payload["messages"]["paging"] = {"count": 100, "total": 250, "page": 1, "pages": 3}
        mock_urlopen.return_value = _mock_urlopen(payload)
        notes: list[str] = []
        with patch.object(slack_collector, "MAX_PAGES", 1):
            slack_collector.collect_user_messages(
                PROFILES,
                WINDOW_FROM,
                WINDOW_TO,
                token=TOKEN,
                classify_project=lambda text, profiles: _classify(text, profiles),
                make_event=_make_event,
                notes=notes,
            )
        self.assertTrue(notes)
        self.assertIn("may be missing", notes[0])

    def test_desktop_detection_does_not_read_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            slack_dir = home / ".config" / "Slack"
            slack_dir.mkdir(parents=True)
            (slack_dir / "secret-store").write_text("SECRET_BODY_DO_NOT_LEAK", encoding="utf-8")
            found = slack_collector.detect_slack_desktop(home)
            self.assertEqual(found, slack_dir)


class SlackCollectorStatusTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("core.integration_keys.stored_value", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, args, collect_slack):
        return collect_all_events(
            PROFILES,
            WINDOW_FROM,
            WINDOW_TO,
            args,
            Path("TIMELOG.md"),
            **_pipeline_kwargs(collect_slack),
        )

    def test_disabled_missing_token_status(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""}, clear=False):
            _events, status = self._run(_registry_args(), lambda *_: [{"source": "Slack"}])
        self.assertFalse(status["Slack"]["enabled"])
        self.assertEqual(status["Slack"]["events"], 0)
        self.assertIn("token", status["Slack"]["reason"].lower())

    def test_disabled_by_setting_status(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            _events, status = self._run(
                _registry_args(slack_source="off"), lambda *_: [{"source": "Slack"}]
            )
        self.assertFalse(status["Slack"]["enabled"])
        self.assertIn("off", status["Slack"]["reason"].lower())

    def test_enabled_zero_events_status(self):
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            events, status = self._run(_registry_args(), lambda *_: [])
        self.assertTrue(status["Slack"]["enabled"])
        self.assertEqual(status["Slack"]["events"], 0)
        self.assertEqual(events, [])

    def test_enabled_with_events_status(self):
        row = _make_event("Slack", WINDOW_FROM, "posted in #project-alpha", "project-alpha")
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            events, status = self._run(_registry_args(), lambda *_: [row])
        self.assertTrue(status["Slack"]["enabled"])
        self.assertEqual(status["Slack"]["events"], 1)
        self.assertEqual(events[0]["source"], "Slack")

    def test_collector_error_status(self):
        def boom(*_args):
            raise RuntimeError("Slack API error: invalid_auth")

        with patch.dict(os.environ, {"SLACK_USER_TOKEN": TOKEN}, clear=False):
            events, status = self._run(_registry_args(), boom)
        self.assertEqual(events, [])
        self.assertTrue(status["Slack"].get("failed"))
        self.assertIn("invalid_auth", status["Slack"]["reason"])


class SlackDoctorTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("core.integration_keys.stored_value", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _row(self, mode: str, env: dict, home: Path | None = None):
        table = MagicMock()
        rows = []
        table.add_row.side_effect = lambda *args: rows.append(args)
        with patch.dict(os.environ, env, clear=False):
            add_slack_doctor_row(table, mode, home=home or Path("/tmp/missing-home"))
        return rows[0]

    def test_doctor_not_configured_without_token(self):
        label, icon, detail = self._row("auto", {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""})
        self.assertEqual(label, "Slack Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", detail)
        self.assertIn("docs/runbooks/slack-source.md", detail)
        self.assertNotIn(TOKEN, detail)

    def test_doctor_enabled_never_prints_token(self):
        label, icon, detail = self._row("auto", {"SLACK_USER_TOKEN": TOKEN})
        self.assertEqual(label, "Slack Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("token present", detail)
        self.assertNotIn(TOKEN, detail)

    def test_doctor_off_shows_disabled(self):
        _label, icon, detail = self._row("off", {"SLACK_USER_TOKEN": TOKEN})
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Disabled", detail)

    def test_doctor_notes_desktop_without_using_it_as_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".config" / "Slack").mkdir(parents=True)
            _label, _icon, detail = self._row(
                "auto", {"SLACK_USER_TOKEN": "", "SLACK_API_TOKEN": ""}, home=home
            )
        self.assertIn("Slack desktop found", detail)
        self.assertIn("Not configured", detail)


class SlackConnectionCheckTests(unittest.TestCase):
    """The web view asks whether a saved key works; Slack refuses with HTTP 200."""

    def check(self, answer, token=TOKEN):
        reply = MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps(answer).encode("utf-8")
        with patch.dict(os.environ, {"SLACK_USER_TOKEN": token, "SLACK_API_TOKEN": ""}, clear=False), patch(
            "core.integration_keys.stored_value", return_value=""
        ), patch.object(slack_collector, "urlopen", return_value=reply) as opened:
            code, body = handle_connection_check({"service": "slack"}, data_dir=None)
        self.assertEqual(code, 200)
        self.assertNotIn(TOKEN, str(body))
        return body["data"]["state"], opened

    def test_a_key_that_may_search_is_ok_and_asks_for_one_message_only(self):
        state, opened = self.check({"ok": True, "messages": {"matches": []}})
        self.assertEqual(state, "ok")
        url = opened.call_args.args[0].full_url
        self.assertIn("search.messages", url)
        self.assertIn("count=1", url)

    def test_slacks_refusals_become_something_a_person_can_act_on(self):
        for word, state in (
            ("invalid_auth", "rejected"),
            ("token_revoked", "rejected"),
            ("missing_scope", "no_private_access"),
            ("not_allowed_token_type", "no_private_access"),
            ("internal_error", "unreachable"),
        ):
            with self.subTest(word):
                self.assertEqual(self.check({"ok": False, "error": word})[0], state)

    def test_no_key_asks_nothing(self):
        state, opened = self.check({}, token="")
        self.assertEqual(state, "missing")
        opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
