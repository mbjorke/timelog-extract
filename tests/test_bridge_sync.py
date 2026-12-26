"""Tests for sync source discovery, calendar-name resolution, and forced refresh on ``gittan serve``."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import local_bridge as bridge
from core.bridge_sync import discover_sync_sources, resolve_calendar_names


class ResolveCalendarNamesTests(unittest.TestCase):
    def test_precedence_env_over_file_over_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "timelog_projects.json"
            cfg.write_text(json.dumps({"calendar_names": "ConfigCal"}), encoding="utf-8")
            data_dir = root / "gittan-home"
            data_dir.mkdir()
            (data_dir / "calendar-names").write_text("# comment\nFileCal\nWork # inline\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": "EnvCal, --bad"}, clear=False):
                self.assertEqual(resolve_calendar_names(cfg, data_dir), "EnvCal")

            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False):
                self.assertEqual(resolve_calendar_names(cfg, data_dir), "FileCal,Work")

            (data_dir / "calendar-names").unlink()
            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False):
                self.assertEqual(resolve_calendar_names(cfg, data_dir), "ConfigCal")

    def test_rejects_flag_injection_and_control_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "timelog_projects.json"
            cfg.write_text(json.dumps({"calendar_names": ["--evil", "Work\nTeam"]}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False):
                self.assertEqual(resolve_calendar_names(cfg), "Work Team")


class ReportRefreshAndCalendarArgsTests(unittest.TestCase):
    def tearDown(self) -> None:
        bridge.clear_report_cache()

    def test_report_args_rejects_non_boolean_refresh(self) -> None:
        with self.assertRaises(bridge.BadRequest):
            bridge.report_args({"refresh": "yes"})

    def test_report_args_includes_calendar_flags_when_configured(self) -> None:
        args = bridge.report_args(
            {"from": "2026-04-01", "to": "2026-04-07"},
            calendar_names="Work,Personal:ignore",
        )
        self.assertIn("--calendar-source", args)
        idx = args.index("--calendar-source")
        self.assertEqual(args[idx : idx + 4], ["--calendar-source", "on", "--calendar-names", "Work,Personal:ignore"])

    def test_report_refresh_bypasses_fresh_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")
            data_dir = root / "gittan-home"
            data_dir.mkdir()

            calls: list[list[str]] = []

            def fake_runner(args: list[str]) -> tuple[bool, str]:
                calls.append(args)
                return True, json.dumps({"run": len(calls), "sessions": []})

            config = bridge.BridgeConfig(
                port=8787,
                projects_config=cfg_path,
                runner=fake_runner,
                data_dir=data_dir,
            )

            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False):
                s1, p1 = bridge.handle("report", {"from": "2026-04-01", "to": "2026-04-07"}, config)
                self.assertEqual(s1, 200)
                self.assertTrue(p1["ok"])
                self.assertEqual(p1["data"]["run"], 1)
                self.assertIsInstance(p1["syncSources"], list)

                # Normal request hits the fresh cache.
                s2, p2 = bridge.handle("report", {"from": "2026-04-01", "to": "2026-04-07"}, config)
                self.assertEqual(s2, 200)
                self.assertEqual(p2["data"]["run"], 1)
                self.assertEqual(len(calls), 1)

                # Explicit refresh=True bypasses the cache and updates it.
                s3, p3 = bridge.handle("report", {"from": "2026-04-01", "to": "2026-04-07", "refresh": True}, config)
                self.assertEqual(s3, 200)
                self.assertTrue(p3["ok"])
                self.assertEqual(p3["data"]["run"], 2)
                self.assertEqual(len(calls), 2)

                # Subsequent cached call receives the freshly refreshed payload.
                s4, p4 = bridge.handle("report", {"from": "2026-04-01", "to": "2026-04-07"}, config)
                self.assertEqual(s4, 200)
                self.assertEqual(p4["data"]["run"], 2)
                self.assertEqual(len(calls), 2)

    def test_report_passes_configured_calendar_names_to_runner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": [], "calendar_names": "Work"}), encoding="utf-8")
            data_dir = root / "gittan-home"
            data_dir.mkdir()

            seen_args: list[list[str]] = []

            def fake_runner(args: list[str]) -> tuple[bool, str]:
                seen_args.append(args)
                return True, json.dumps({"sessions": []})

            config = bridge.BridgeConfig(
                port=8787,
                projects_config=cfg_path,
                runner=fake_runner,
                data_dir=data_dir,
            )

            with mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False):
                status, payload = bridge.handle("report", {"from": "2026-04-01", "to": "2026-04-07"}, config)
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertEqual(len(seen_args), 1)
            self.assertIn("--calendar-source", seen_args[0])
            self.assertIn("Work", seen_args[0])


class DiscoverSyncSourcesTests(unittest.TestCase):
    def test_discovers_only_present_local_and_configured_external_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            (fake_home / ".claude" / "projects").mkdir(parents=True)
            worklog = root / "TIMELOG.md"
            worklog.write_text("# TIMELOG\n", encoding="utf-8")
            repo_dir = root / "repo-alpha"
            repo_dir.mkdir()

            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "worklog": str(worklog),
                        "calendar_names": "Work",
                        "git_commits": "on",
                        "projects": [{"name": "project-alpha", "git_repo": str(repo_dir)}],
                    }
                ),
                encoding="utf-8",
            )
            data_dir = root / "gittan-home"
            data_dir.mkdir()

            with (
                mock.patch("collectors.calendar.detect_calendar_db", return_value=(root / "cal.sqlitedb", "ok")),
                mock.patch("collectors.github.github_source_enabled", return_value=(True, None)),
                mock.patch("collectors.toggl.toggl_source_enabled", return_value=(False, "missing")),
                mock.patch("collectors.jira.jira_sync_enabled", return_value=(False, "missing")),
                mock.patch(
                    "core.nocfo_client.inspect_nocfo_credentials",
                    return_value=mock.Mock(credentials=None),
                ),
                mock.patch("collectors.chrome.chrome_history_paths", return_value=[]),
                mock.patch("collectors.mail.detect_mail_root", return_value=(None, "missing")),
                mock.patch("collectors.zed._find_zed_db", return_value=None),
                mock.patch("collectors.conductor._find_conductor_db", return_value=None),
                mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False),
            ):
                sources = discover_sync_sources(cfg_path, data_dir, home=fake_home, workspace_root=root)

            by_id = {item["id"]: item for item in sources}
            self.assertEqual(set(by_id.keys()), {"calendar", "github", "claude-code", "timelog", "git"})
            self.assertTrue(by_id["calendar"]["ready"])
            self.assertEqual(by_id["calendar"]["detail"], "Work")
            self.assertTrue(by_id["github"]["ready"])

    def test_calendar_without_names_is_listed_as_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")

            with (
                mock.patch("collectors.calendar.detect_calendar_db", return_value=(root / "cal.sqlitedb", "ok")),
                mock.patch("collectors.github.github_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.toggl.toggl_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.jira.jira_sync_enabled", return_value=(False, "off")),
                mock.patch(
                    "core.nocfo_client.inspect_nocfo_credentials",
                    return_value=mock.Mock(credentials=None),
                ),
                mock.patch("collectors.chrome.chrome_history_paths", return_value=[]),
                mock.patch("collectors.mail.detect_mail_root", return_value=(None, "missing")),
                mock.patch("collectors.zed._find_zed_db", return_value=None),
                mock.patch("collectors.conductor._find_conductor_db", return_value=None),
                mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False),
            ):
                sources = discover_sync_sources(cfg_path, home=fake_home, workspace_root=root)

            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["id"], "calendar")
            self.assertFalse(sources[0]["ready"])

    def test_unreadable_chrome_folder_does_not_block_discovery_or_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")

            with (
                mock.patch("collectors.calendar.detect_calendar_db", return_value=(None, "missing")),
                mock.patch("collectors.github.github_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.toggl.toggl_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.jira.jira_sync_enabled", return_value=(False, "off")),
                mock.patch(
                    "core.nocfo_client.inspect_nocfo_credentials",
                    return_value=mock.Mock(credentials=None),
                ),
                mock.patch("collectors.chrome.chrome_history_paths", side_effect=PermissionError("denied")),
                mock.patch("collectors.mail.detect_mail_root", return_value=(None, "missing")),
                mock.patch("collectors.zed._find_zed_db", return_value=None),
                mock.patch("collectors.conductor._find_conductor_db", return_value=None),
                mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False),
            ):
                sources = discover_sync_sources(cfg_path, home=fake_home, workspace_root=root)

            by_id = {item["id"]: item for item in sources}
            self.assertIn("chrome", by_id)
            self.assertFalse(by_id["chrome"]["ready"])

    def test_cursor_detected_from_state_vscdb_or_logs_without_storage_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            state_db = fake_home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
            state_db.parent.mkdir(parents=True)
            state_db.write_text("", encoding="utf-8")
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")

            with (
                mock.patch("collectors.calendar.detect_calendar_db", return_value=(None, "missing")),
                mock.patch("collectors.github.github_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.toggl.toggl_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.jira.jira_sync_enabled", return_value=(False, "off")),
                mock.patch(
                    "core.nocfo_client.inspect_nocfo_credentials",
                    return_value=mock.Mock(credentials=None),
                ),
                mock.patch("collectors.chrome.chrome_history_paths", return_value=[]),
                mock.patch("collectors.mail.detect_mail_root", return_value=(None, "missing")),
                mock.patch("collectors.zed._find_zed_db", return_value=None),
                mock.patch("collectors.conductor._find_conductor_db", return_value=None),
                mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False),
            ):
                sources = discover_sync_sources(cfg_path, home=fake_home, workspace_root=root)

            by_id = {item["id"]: item for item in sources}
            self.assertIn("cursor", by_id)
            self.assertTrue(by_id["cursor"]["ready"])

    def test_default_worklog_detected_without_config_worklog_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            (root / "TIMELOG.md").write_text("# TIMELOG\n", encoding="utf-8")
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")

            with (
                mock.patch("collectors.calendar.detect_calendar_db", return_value=(None, "missing")),
                mock.patch("collectors.github.github_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.toggl.toggl_source_enabled", return_value=(False, "off")),
                mock.patch("collectors.jira.jira_sync_enabled", return_value=(False, "off")),
                mock.patch(
                    "core.nocfo_client.inspect_nocfo_credentials",
                    return_value=mock.Mock(credentials=None),
                ),
                mock.patch("collectors.chrome.chrome_history_paths", return_value=[]),
                mock.patch("collectors.mail.detect_mail_root", return_value=(None, "missing")),
                mock.patch("collectors.zed._find_zed_db", return_value=None),
                mock.patch("collectors.conductor._find_conductor_db", return_value=None),
                mock.patch.dict(os.environ, {"GITTAN_CALENDAR_NAMES": ""}, clear=False),
            ):
                sources = discover_sync_sources(cfg_path, home=fake_home, workspace_root=root)

            by_id = {item["id"]: item for item in sources}
            self.assertIn("timelog", by_id)
            self.assertTrue(by_id["timelog"]["ready"])

    def test_get_sync_sources_route_and_post_405(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "timelog_projects.json"
            cfg_path.write_text(json.dumps({"projects": []}), encoding="utf-8")
            config = bridge.BridgeConfig(port=8787, projects_config=cfg_path, data_dir=root)

            fake_sources = [
                {"id": "calendar", "name": "Calendar", "kind": "calendar", "ready": True, "detail": "Work"},
                {"id": "github", "name": "GitHub", "kind": "external", "ready": False, "detail": "Off"},
            ]
            with mock.patch("core.local_bridge.discover_sync_sources", return_value=fake_sources):
                status, payload = bridge.handle_get("sync-sources", "", config)
                self.assertEqual(status, 200)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["data"]["count"], 1)
                self.assertEqual(payload["data"]["sources"], fake_sources)

            post_status, _ = bridge.handle("sync-sources", {}, config)
            self.assertEqual(post_status, 405)


if __name__ == "__main__":
    unittest.main()
