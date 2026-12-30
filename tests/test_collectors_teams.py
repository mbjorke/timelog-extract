"""Fixture-only Microsoft Teams collector tests. Never reads live user data."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from collectors.teams import (
    NEW_TEAMS_NEEDS_ON,
    TEAMS_SOURCE,
    collect_teams,
    detect_teams_install,
    teams_history_candidates,
    teams_source_enabled,
)
from core.chrome_epoch import CHROME_EPOCH_DELTA_US
from core.collector_registry import build_collector_specs
from core.pipeline import _run_collector
from core.sources import canonical_source_name, get_source_role

UNREAD_CHAT_TEXT = "UNREAD_CHAT_TEXT_DO_NOT_LEAK"


def _make_event(source, ts, detail, project, anchors=None):
    event = {"source": source, "timestamp": ts, "detail": detail, "project": project}
    if anchors:
        event["anchors"] = anchors
    return event


def _chrome_visit(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1_000_000) + CHROME_EPOCH_DELTA_US


def _write_history(path: Path, rows: list[tuple[datetime, str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
        conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
        for idx, (ts, url, title) in enumerate(rows, start=1):
            conn.execute("INSERT INTO urls (id, url, title) VALUES (?, ?, ?)", (idx, url, title))
            conn.execute(
                "INSERT INTO visits (url, visit_time) VALUES (?, ?)",
                (idx, _chrome_visit(ts)),
            )
        conn.commit()
    finally:
        conn.close()


def _classic_history(home: Path) -> Path:
    return home / "Library" / "Application Support" / "Microsoft" / "Teams" / "History"


def _v2_history(home: Path) -> Path:
    return (
        home
        / "Library"
        / "Containers"
        / "com.microsoft.teams2"
        / "Data"
        / "Library"
        / "Application Support"
        / "Microsoft"
        / "MSTeams"
        / "EBWebView"
        / "WV2Profile_tfw"
        / "History"
    )


def _linux_history(home: Path) -> Path:
    return home / ".config" / "Microsoft" / "Microsoft Teams" / "History"


class TeamsCollectorTests(unittest.TestCase):
    window_from = datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc)
    window_to = datetime(2026, 4, 1, 23, 59, tzinfo=timezone.utc)

    def _collect(self, home: Path, token: str = "", **kwargs):
        return collect_teams(
            kwargs.get("profiles", [{"name": "project-alpha", "match_terms": ["alpha"]}]),
            kwargs.get("dt_from", self.window_from),
            kwargs.get("dt_to", self.window_to),
            home,
            kwargs.get(
                "classify",
                lambda hay, profiles: (
                    "project-alpha" if "alpha" in hay.lower() else "Uncategorized"
                ),
            ),
            _make_event,
            token=token,
            app_containers=kwargs.get("app_containers", False),
        )

    def test_local_history_extracts_title_and_classifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_history(
                _classic_history(home),
                [
                    (
                        datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/l/chat/1",
                        "Project Alpha standup | Microsoft Teams",
                    )
                ],
            )
            events = self._collect(home)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["source"], TEAMS_SOURCE)
            self.assertEqual(events[0]["detail"], "Project Alpha standup")
            self.assertEqual(events[0]["project"], "project-alpha")
            blob = json.dumps(events[0], default=str)
            self.assertNotIn(UNREAD_CHAT_TEXT, blob)

    def test_v2_and_linux_history_paths_are_discovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_history(
                _v2_history(home),
                [
                    (
                        datetime(2026, 4, 1, 11, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Channel General | Microsoft Teams",
                    )
                ],
            )
            _write_history(
                _linux_history(home),
                [
                    (
                        datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc),
                        "https://teams.live.com/",
                        "Linux chat | Microsoft Teams",
                    )
                ],
            )
            paths = {str(p) for p in teams_history_candidates(home, app_containers=True)}
            self.assertTrue(any("WV2Profile_tfw" in p for p in paths))
            self.assertTrue(any(".config/Microsoft/Microsoft Teams" in p for p in paths))
            events = self._collect(home, app_containers=True)
            details = {event["detail"] for event in events}
            self.assertIn("Channel General", details)
            self.assertIn("Linux chat", details)

    def test_new_teams_on_macos_is_left_alone_until_asked_for(self):
        # macOS stops the reading process with a question about the app's data, and
        # `gittan serve` has nobody to answer it.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""}
        ):
            home = Path(tmp)
            visit = datetime(2026, 4, 1, 11, 0, tzinfo=timezone.utc)
            _write_history(_v2_history(home), [(visit, "https://teams.microsoft.com/", "Channel General")])
            (home / "Applications" / "Microsoft Teams.app").mkdir(parents=True)

            looked_at: list[str] = []
            for name in ("exists", "is_dir", "is_file", "stat", "rglob", "glob"):
                original = getattr(Path, name)

                def spy(path, *args, _original=original, **kwargs):
                    looked_at.append(str(path))
                    return _original(path, *args, **kwargs)

                patcher = patch.object(Path, name, spy)
                patcher.start()
                self.addCleanup(patcher.stop)

            auto = teams_source_enabled(SimpleNamespace(teams_source="auto"), home=home)
            self.assertEqual(self._collect(home), [])
            self.assertTrue(looked_at)
            self.assertFalse([path for path in looked_at if "Containers" in path])
            self.assertEqual(auto, (False, NEW_TEAMS_NEEDS_ON))
            self.assertEqual(teams_source_enabled(SimpleNamespace(teams_source="on"), home=home), (True, None))

    def test_date_window_filters_visits(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_history(
                _classic_history(home),
                [
                    (
                        datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "In window | Microsoft Teams",
                    ),
                    (
                        datetime(2026, 4, 3, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Out of window | Microsoft Teams",
                    ),
                ],
            )
            events = self._collect(home)
            self.assertEqual([event["detail"] for event in events], ["In window"])

    def test_message_store_beside_history_is_never_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            history = _classic_history(home)
            _write_history(
                history,
                [
                    (
                        datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Safe title | Microsoft Teams",
                    )
                ],
            )
            leak = history.parent / "IndexedDB" / "https_teams.microsoft.com_0.indexeddb.leveldb"
            leak.mkdir(parents=True)
            (leak / "000003.log").write_text(UNREAD_CHAT_TEXT, encoding="utf-8")
            events = self._collect(home)
            self.assertEqual(events[0]["detail"], "Safe title")
            self.assertNotIn(UNREAD_CHAT_TEXT, json.dumps(events, default=str))

    def test_auto_without_history_or_token_is_disabled(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ",
            {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""},
            clear=False,
        ):
            enabled, reason = teams_source_enabled(
                SimpleNamespace(teams_source="auto"), home=Path(tmp)
            )
            self.assertFalse(enabled)
            self.assertIn("no Microsoft Teams History or Graph token", reason or "")

    def test_off_reads_nothing_even_when_history_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_history(
                _classic_history(home),
                [
                    (
                        datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Should not collect | Microsoft Teams",
                    )
                ],
            )
            enabled, reason = teams_source_enabled(
                SimpleNamespace(teams_source="off"), home=home
            )
            self.assertFalse(enabled)
            self.assertIn("disabled", reason or "")

    def test_on_without_prereq_reports_clear_reason(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ",
            {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""},
            clear=False,
        ):
            enabled, reason = teams_source_enabled(
                SimpleNamespace(teams_source="on"), home=Path(tmp)
            )
            self.assertFalse(enabled)
            self.assertIn("Teams on but", reason or "")

    def test_install_without_history_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = home / "Library" / "Application Support" / "Microsoft" / "Teams"
            root.mkdir(parents=True)
            installed, reason = detect_teams_install(home)
            self.assertTrue(installed)
            self.assertEqual(reason, "ok")
            with patch.dict(
                "os.environ",
                {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""},
                clear=False,
            ):
                enabled, disable_reason = teams_source_enabled(
                    SimpleNamespace(teams_source="auto"), home=home
                )
            self.assertFalse(enabled)
            self.assertIn("no readable History", disable_reason or "")

    def test_graph_collects_topic_and_meeting_without_preview(self):
        chats = {
            "value": [
                {
                    "id": "chat-1",
                    "topic": "Project Alpha planning",
                    "chatType": "group",
                    "lastUpdatedDateTime": "2026-04-01T15:00:00Z",
                    "lastMessagePreview": {"body": {"content": UNREAD_CHAT_TEXT}},
                }
            ]
        }
        meetings = {
            "value": [
                {
                    "id": "meet-1",
                    "subject": "Project Alpha review",
                    "isOnlineMeeting": True,
                    "onlineMeetingProvider": "teamsForBusiness",
                    "isAllDay": False,
                    "isCancelled": False,
                    "start": {"dateTime": "2026-04-01T16:00:00.0000000", "timeZone": "UTC"},
                    "body": {"content": UNREAD_CHAT_TEXT},
                }
            ]
        }

        def fake_urlopen(req, timeout=20):
            url = req.full_url
            payload = chats if "/me/chats" in url else meetings
            return _FakeResponse(payload)

        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.teams.urlopen", side_effect=fake_urlopen):
                events = self._collect(Path(tmp), token="example-graph-token")
        details = [event["detail"] for event in events]
        self.assertIn("Project Alpha planning", details)
        self.assertIn("Project Alpha review", details)
        kinds = {event["teams_kind"] for event in events}
        self.assertEqual(kinds, {"chat", "meeting"})
        blob = json.dumps(events, default=str)
        self.assertNotIn(UNREAD_CHAT_TEXT, blob)
        self.assertNotIn("lastMessagePreview", blob)

    def test_graph_http_error_raises(self):
        def fake_urlopen(req, timeout=20):
            raise HTTPError(req.full_url, 401, "unauthorized", hdrs=None, fp=BytesIO(b"{}"))

        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.teams.urlopen", side_effect=fake_urlopen):
                with self.assertRaises(RuntimeError) as ctx:
                    self._collect(Path(tmp), token="example-graph-token")
        self.assertIn("HTTP 401", str(ctx.exception))

    def test_source_label_and_role(self):
        self.assertEqual(canonical_source_name("teams"), "Microsoft Teams")
        self.assertEqual(canonical_source_name("Teams"), "Microsoft Teams")
        self.assertEqual(get_source_role("Microsoft Teams"), "passive_context")

    def test_registry_and_collector_status_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.dict(
                "os.environ",
                {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""},
                clear=False,
            ):
                specs = _teams_specs(home, teams_source="auto")
            teams = next(spec for spec in specs if spec.name == "Microsoft Teams")
            self.assertFalse(teams.enabled)
            self.assertTrue(teams.reason)

            _write_history(
                _classic_history(home),
                [
                    (
                        datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Status title | Microsoft Teams",
                    )
                ],
            )
            specs = _teams_specs(
                home,
                teams_source="auto",
                collector=lambda profiles, start, end: self._collect(home),
            )
            teams = next(spec for spec in specs if spec.name == "Microsoft Teams")
            self.assertTrue(teams.enabled)
            events, status = _run_collector(teams, [], self.window_from, self.window_to)
            self.assertEqual(status["enabled"], True)
            self.assertEqual(status["events"], 1)
            self.assertEqual(events[0]["source"], "Microsoft Teams")

            def boom(*_args, **_kwargs):
                raise RuntimeError("fixture failure")

            specs = _teams_specs(home, teams_source="on", collector=boom)
            teams = next(spec for spec in specs if spec.name == "Microsoft Teams")
            _events, status = _run_collector(teams, [], self.window_from, self.window_to)
            self.assertTrue(status.get("failed"))
            self.assertIn("collector error", status["reason"])

            specs = _teams_specs(home, teams_source="off")
            teams = next(spec for spec in specs if spec.name == "Microsoft Teams")
            self.assertFalse(teams.enabled)
            self.assertIn("off", teams.reason or "")

    def test_titles_are_not_label_anchors(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_history(
                _classic_history(home),
                [
                    (
                        datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Project Alpha standup | Microsoft Teams",
                    )
                ],
            )
            events = self._collect(home)
            self.assertNotIn("anchors", events[0])

    def test_meeting_only_sessions_do_not_create_hours(self):
        from core.analytics import estimate_hours_by_day, group_by_day
        from core.domain import compute_sessions, session_duration_hours
        from core.sources import AI_SOURCES

        events = [
            {
                "source": "Microsoft Teams",
                "timestamp": datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                "detail": "Project Alpha review",
                "project": "project-alpha",
                "teams_kind": "meeting",
            },
            {
                "source": "Microsoft Teams",
                "timestamp": datetime(2026, 4, 1, 9, 10, tzinfo=timezone.utc),
                "detail": "Project Alpha follow-up",
                "project": "project-alpha",
                "teams_kind": "meeting",
            },
        ]
        days = group_by_day(events, timezone.utc)

        def _dur(evts, start, end, min_s, min_p):
            return session_duration_hours(evts, start, end, min_s, min_p, AI_SOURCES)

        overall = estimate_hours_by_day(days, 15, 15, 5, compute_sessions, _dur)
        self.assertEqual(overall["2026-04-01"]["hours"], 0.0)

    def test_meetings_do_not_extend_work_span(self):
        from core.analytics import estimate_hours_by_day, group_by_day
        from core.domain import compute_sessions, session_duration_hours
        from core.sources import AI_SOURCES

        events = [
            {
                "source": "Microsoft Teams",
                "timestamp": datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                "detail": "Project Alpha review",
                "project": "project-alpha",
                "teams_kind": "meeting",
            },
            {
                "source": "Cursor",
                "timestamp": datetime(2026, 4, 1, 9, 10, tzinfo=timezone.utc),
                "detail": "edit",
                "project": "project-alpha",
            },
            {
                "source": "Microsoft Teams",
                "timestamp": datetime(2026, 4, 1, 9, 14, tzinfo=timezone.utc),
                "detail": "Project Alpha follow-up",
                "project": "project-alpha",
                "teams_kind": "meeting",
            },
        ]
        days = group_by_day(events, timezone.utc)

        def _dur(evts, start, end, min_s, min_p):
            return session_duration_hours(evts, start, end, min_s, min_p, AI_SOURCES)

        overall = estimate_hours_by_day(days, 15, 15, 5, compute_sessions, _dur)
        # Cursor is not an AI_SOURCES floor; one point uses the passive minimum,
        # not the span between the surrounding meetings.
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 5 / 60)

    def _event(self, minute, *, project="project-alpha", source="Cursor", **extra):
        ts = datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc) + timedelta(minutes=minute)
        return {"source": source, "timestamp": ts, "detail": f"{project} {minute}", "project": project, **extra}

    def _meeting(self, minute, **kwargs):
        return self._event(minute, source="Microsoft Teams", teams_kind="meeting", **kwargs)

    def _project_hours(self, events):
        from core.analytics import estimate_hours_by_day, group_by_day
        from core.domain import compute_sessions, session_duration_hours
        from core.project_hours import build_project_reports_from_sessions
        from core.sources import AI_SOURCES

        def _dur(evts, start, end, min_s, min_p, ai=AI_SOURCES):
            return session_duration_hours(evts, start, end, min_s, min_p, ai)

        overall = estimate_hours_by_day(
            group_by_day(events, timezone.utc), 15, 15, 5, compute_sessions, _dur
        )
        reports = build_project_reports_from_sessions(
            overall,
            session_duration_hours_fn=_dur,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        return {name: days["2026-04-01"]["hours"] for name, days in reports.items()}

    def test_meeting_does_not_bridge_two_work_sessions(self):
        work = [self._event(0), self._event(28)]
        without = self._project_hours(work)
        self.assertEqual(self._project_hours(work + [self._meeting(14)]), without)

    def test_meeting_does_not_take_hours_from_another_project(self):
        work = [self._event(0, source="TIMELOG.md"), self._event(10), self._event(20)]
        without = self._project_hours(work)
        with_meeting = self._project_hours(work + [self._meeting(12, project="project-beta")])
        self.assertEqual(with_meeting, without)

    def test_meeting_does_not_claim_chats_without_a_project(self):
        chats = [self._event(m, project="Uncategorized", source="Cursor (agent)") for m in (0, 10, 20)]
        without = self._project_hours(chats)
        self.assertGreater(without["Uncategorized"], 0)
        self.assertEqual(self._project_hours(chats + [self._meeting(12)]), without)

    def test_meeting_beside_a_time_block_does_not_add_the_minimum(self):
        block = self._event(0, source="Calendar")
        block["span_end"] = block["timestamp"] + timedelta(minutes=2)
        without = self._project_hours([block])
        self.assertEqual(self._project_hours([block, self._meeting(4)]), without)

    def test_replayed_meeting_is_still_a_meeting(self):
        from core.evidence_store import capture_events, replay_into_events

        with tempfile.TemporaryDirectory() as tmp:
            capture_events([self._meeting(0), self._meeting(10)], base_dir=Path(tmp))
            events, count = replay_into_events([], self.window_from, self.window_to, base_dir=Path(tmp))
        self.assertEqual(count, 2)
        self.assertEqual({event["teams_kind"] for event in events}, {"meeting"})
        self.assertEqual(self._project_hours(events), {})

    def test_only_teams_meetings_are_read_and_private_subjects_stay_out(self):
        base = {
            "start": {"dateTime": "2026-04-01T10:00:00", "timeZone": "UTC"},
            "isOnlineMeeting": True,
            "onlineMeetingProvider": "teamsForBusiness",
            "sensitivity": "normal",
            "responseStatus": {"response": "accepted"},
        }
        meetings = [
            {**base, "id": "1", "subject": "Alpha review"},
            {**base, "id": "2", "subject": "Dentist", "isOnlineMeeting": False, "onlineMeetingProvider": "unknown"},
            {**base, "id": "3", "subject": "Salary talk", "sensitivity": "private"},
            {**base, "id": "4", "subject": "Declined call", "responseStatus": {"response": "declined"}},
        ]

        def fake_urlopen(req, timeout=20):
            return _FakeResponse({"value": [] if "/me/chats" in req.full_url else meetings})

        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.teams.urlopen", side_effect=fake_urlopen):
                events = self._collect(Path(tmp), token="example-graph-token")
        self.assertEqual([event["detail"] for event in events], ["Alpha review", "Teams meeting"])

    def test_reopening_one_chat_does_not_outweigh_the_work(self):
        work = [self._event(0, source="TIMELOG.md"), *(self._event(m) for m in range(10, 61, 10))]
        chat = [
            {**self._event(m, project="project-beta", source="Microsoft Teams"), "detail": "Beta chat"}
            for m in range(1, 13)
        ]
        once = self._project_hours(work + chat[:1])
        self.assertEqual(self._project_hours(work + chat), once)

    def test_failed_graph_page_keeps_earlier_pages(self):
        def fake_urlopen(req, timeout=20):
            if "skiptoken" in req.full_url:
                raise HTTPError(req.full_url, 503, "unavailable", hdrs=None, fp=BytesIO(b"{}"))
            if "/me/chats" in req.full_url:
                # Microsoft Graph documents $top but not $select for this endpoint.
                self.assertNotIn("$select", req.full_url)
                return _FakeResponse(
                    {
                        "value": [{"id": "c", "topic": "Kept topic", "lastUpdatedDateTime": "2026-04-01T15:00:00Z"}],
                        "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/chats?$skiptoken=more",
                    }
                )
            return _FakeResponse({"value": []})

        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.teams.urlopen", side_effect=fake_urlopen):
                events = self._collect(Path(tmp), token="example-graph-token")
        self.assertEqual([event["detail"] for event in events], ["Kept topic"])
        self.assertIn("HTTP 503", events.note)

    def test_later_history_failure_keeps_earlier_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            good = _classic_history(home)
            _write_history(
                good,
                [
                    (
                        datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
                        "https://teams.microsoft.com/",
                        "Kept title | Microsoft Teams",
                    )
                ],
            )
            bad = _linux_history(home)
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_bytes(b"not a sqlite database")
            events = self._collect(home)
            self.assertEqual([event["detail"] for event in events], ["Kept title"])
            self.assertTrue(getattr(events, "note", ""))

    def test_graph_page_cap_sets_note(self):
        pages = {"n": 0}

        def fake_urlopen(req, timeout=20):
            pages["n"] += 1
            if "/me/chats" in req.full_url:
                return _FakeResponse(
                    {
                        "value": [],
                        "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/chats?$skiptoken=more",
                    }
                )
            return _FakeResponse({"value": []})

        with tempfile.TemporaryDirectory() as tmp:
            with patch("collectors.teams.urlopen", side_effect=fake_urlopen):
                events = self._collect(Path(tmp), token="example-graph-token")
        self.assertEqual(list(events), [])
        self.assertIn("paging stopped", getattr(events, "note", ""))


class _FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _teams_specs(home: Path, *, teams_source: str, collector=None):
    class Args:
        chrome_source = "on"
        chrome_collapse_minutes = 12
        github_source = "off"
        github_user = None
        toggl_source = "off"
        toggl_api_token = None
        calendar_source = "off"
        mail_source = "off"
        email = None

    Args.teams_source = teams_source  # type: ignore[attr-defined]
    collect = collector or (lambda *_: [])
    return build_collector_specs(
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
        collect_teams=collect,
        home=home,
    )


if __name__ == "__main__":
    unittest.main()
