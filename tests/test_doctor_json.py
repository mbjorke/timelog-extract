"""`gittan doctor --json` and `GET /__gittan/doctor`: the health card's data."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.table import Table
from typer.testing import CliRunner

from core.bridge_doctor import doctor_args, run_doctor
from core.cli import app
from core.doctor_json import doctor_payload, fix_for, table_checks
from core.local_bridge import BridgeConfig, handle, make_server, run_gittan
from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, STYLE_MUTED, WARN_ICON


def _table() -> Table:
    table = Table()
    for col in ("Source / Path", "Status", "Details"):
        table.add_column(col)
    table.add_row("Chrome", FAIL_ICON, f"[{STYLE_MUTED}]Full Disk Access required[/{STYLE_MUTED}]")
    table.add_row("Cursor", OK_ICON, f"[{STYLE_MUTED}]Logs readable[/{STYLE_MUTED}]")
    table.add_row("Screen Time", WARN_ICON, f"[{STYLE_MUTED}]DB locked (try closing app)[/{STYLE_MUTED}]")
    table.add_row("Zed", NA_ICON, f"[{STYLE_MUTED}]Not installed[/{STYLE_MUTED}]")
    return table


class FixHintTests(unittest.TestCase):
    def setUp(self):
        mac = patch("core.doctor_json.sys.platform", "darwin")  # Full Disk Access is a Mac setting
        mac.start()
        self.addCleanup(mac.stop)

    def test_permission_problems_point_to_full_disk_access(self):
        for detail in ("Full Disk Access required", "No read permission: /x", "Operation not permitted"):
            self.assertEqual(fix_for("Chrome", "fail", detail)["key"], "full_disk_access")

    def test_chrome_query_failure_also_points_to_full_disk_access(self):
        self.assertEqual(fix_for("Chrome", "fail", "Query failed: unable to open")["key"], "full_disk_access")

    def test_missing_app_has_no_fix(self):
        self.assertIsNone(fix_for("Chrome", "fail", "DB not found"))

    def test_ok_and_na_have_no_fix(self):
        self.assertIsNone(fix_for("Chrome", "ok", "Full Disk Access required"))
        self.assertIsNone(fix_for("Zed", "na", "Not installed"))

    def test_quiet_source_is_not_an_access_problem(self):
        detail = "Liveness: last event 2026-11-01 — active 3 of the last 30 days — previously active source has gone quiet"
        self.assertIsNone(fix_for("Chrome", "warn", detail))
        self.assertIsNone(fix_for("Calendar", "warn", "Something odd"))

    def test_shadowed_install_gets_reinstall_advice(self):
        detail = "This process: /a/gittan Plain gittan resolves to /b/gittan (older/other install shadows this one)."
        self.assertEqual(fix_for("CLI (gittan on PATH)", "warn", detail)["key"], "cli_shadow")
        self.assertEqual(fix_for("CLI (gittan on PATH)", "warn", "`gittan` not on PATH")["key"], "cli_path")

    def test_missing_git_repo_points_to_the_config_file(self):
        self.assertIn("timelog_projects.json", fix_for("Git commits", "fail", "git_repo path not found (x)")["text"])

    def test_setup_and_worklog(self):
        self.assertEqual(fix_for("Project Config", "fail", "Not found: /a/b.json")["key"], "run_setup")
        self.assertEqual(fix_for("Worklogs (Per-project)", "warn", "Per-project worklogs configured (0/2 accessible)")["key"], "worklog_missing")
        self.assertIsNone(fix_for("Worklogs (Per-project)", "warn", "configured (10/12 accessible)"))


class TableChecksTests(unittest.TestCase):
    def setUp(self):
        mac = patch("core.doctor_json.sys.platform", "darwin")  # Full Disk Access is a Mac setting
        mac.start()
        self.addCleanup(mac.stop)

    def test_rows_become_plain_checks(self):
        checks = table_checks(_table())
        self.assertEqual([c["status"] for c in checks], ["fail", "ok", "warn", "na"])
        self.assertEqual(checks[0]["detail"], "Full Disk Access required")
        self.assertEqual(checks[0]["fix"]["key"], "full_disk_access")
        self.assertEqual(checks[2]["fix"]["key"], "close_app")
        self.assertNotIn("[", checks[1]["detail"])

    def test_payload_counts_and_codecs(self):
        payload = doctor_payload(_table(), next_steps=["Run `gittan setup`."], codec_blocked=["Lovable"], codec_hint="pip install x")
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["counts"], {"ok": 1, "warn": 1, "fail": 2, "na": 1})
        self.assertEqual(payload["checks"][-1]["name"], "Evidence codecs")
        self.assertEqual(payload["checks"][-1]["fix"]["text"], "pip install x")
        self.assertEqual(payload["next_steps"], ["Run `gittan setup`."])


class CliTests(unittest.TestCase):
    def test_doctor_json_prints_only_json(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GITTAN_HOME": tmp}):
            result = CliRunner().invoke(app, ["doctor", "--json", "--offline"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["version"], "1")
        self.assertTrue(payload["offline"])
        names = [c["name"] for c in payload["checks"]]
        self.assertIn("Project Config", names)
        self.assertIn("Chrome", names)

    def test_doctor_json_stays_json_with_a_broken_config(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GITTAN_HOME": tmp}):
            Path(tmp, "timelog_projects.json").write_text("{not json", encoding="utf-8")
            result = CliRunner().invoke(app, ["doctor", "--json", "--offline"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Could not read project config", result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("checks", payload)


class BridgeTests(unittest.TestCase):
    def test_args_offline_unless_live(self):
        self.assertEqual(doctor_args(""), ["doctor", "--json", "--offline"])
        self.assertEqual(doctor_args("live=1"), ["doctor", "--json"])
        self.assertEqual(doctor_args("live=--evil"), ["doctor", "--json", "--offline"])

    def test_run_doctor_wraps_answer(self):
        status, body = run_doctor(lambda args: (True, '{"ok": true, "checks": []}'), "")
        self.assertEqual((status, body["ok"], body["data"]["checks"]), (200, True, []))
        status, body = run_doctor(lambda args: (False, "boom"), "")
        self.assertEqual((status, body["ok"], body["output"]), (200, False, "boom"))
        status, body = run_doctor(lambda args: (True, "not json"), "")
        self.assertFalse(body["ok"])

    def test_post_is_refused(self):
        config = BridgeConfig(port=0, projects_config=Path("/nonexistent.json"))
        self.assertEqual(handle("doctor", {}, config)[0], 405)

    def test_real_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GITTAN_HOME": tmp}):
            config = BridgeConfig(port=0, projects_config=Path(tmp) / "timelog_projects.json", runner=run_gittan)
            server = make_server(config)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=90)
                conn.request("GET", "/__gittan/doctor", headers={
                    "Host": f"127.0.0.1:{config.port}",
                    "Origin": f"http://127.0.0.1:{config.port}",
                })
                res = conn.getresponse()
                body = json.loads(res.read())
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
        self.assertEqual(res.status, 200)
        self.assertTrue(body["ok"], body.get("output"))
        self.assertIn("checks", body["data"])


if __name__ == "__main__":
    unittest.main()
