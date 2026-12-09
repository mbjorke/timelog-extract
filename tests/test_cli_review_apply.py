"""Tests for `gittan review-apply` and the `/__gittan/unmapped` serve route."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from typer.testing import CliRunner

from core import bridge_unmapped
from core.cli import app

CONFIG = {
    "worklog": "TIMELOG.md",
    "projects": [
        {
            "name": "kettu-portal",
            "customer": "Kettu Logistics Oy",
            "match_terms": ["kettu-portal"],
            "tracked_urls": ["kettu.example"],
            "my_own_note": "keep me",
        },
    ],
}


class ReviewApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timelog_projects.json"
        self.path.write_text(json.dumps(CONFIG), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        return CliRunner().invoke(app, ["review-apply", "--config", str(self.path), *args])

    def saved(self, name="kettu-portal"):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return next(p for p in data["projects"] if p["name"] == name)

    def backups(self):
        return list(Path(self.tmp.name).glob("timelog_projects.backup.*.json"))

    def test_links_url_key_and_repo_and_keeps_other_keys(self):
        result = self.run_cli(
            "--json", "--url-key", "https://www.Portal.Kettu.dev/Admin/", "--repo", "github.com/Acme/Kettu-API.git",
            "--", "kettu-portal",
        )
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertEqual(out["added"], {"tracked_urls": ["portal.kettu.dev/Admin"], "match_terms": ["acme/kettu-api"]})
        self.assertFalse(out["created"])
        saved = self.saved()
        self.assertEqual(saved["tracked_urls"], ["kettu.example", "portal.kettu.dev/Admin"])
        self.assertEqual(saved["match_terms"], ["kettu-portal", "acme/kettu-api"])
        self.assertEqual(saved["my_own_note"], "keep me")
        self.assertEqual(len(self.backups()), 1)

    def test_known_values_change_nothing(self):
        result = self.run_cli("--json", "--url-key", "KETTU.example", "kettu-portal")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertFalse(json.loads(result.output)["changed"])
        self.assertEqual(self.backups(), [])

    def test_dry_run_writes_nothing(self):
        before = self.path.read_text(encoding="utf-8")
        result = self.run_cli("--json", "--dry-run", "--repo", "acme/new", "kettu-portal")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertTrue(json.loads(result.output)["changed"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_unknown_project_needs_create(self):
        result = self.run_cli("--repo", "acme/new-site", "new-site")
        self.assertEqual(result.exit_code, 2)
        result = self.run_cli("--json", "--create", "--customer", "Acme Oy", "--repo", "acme/new-site", "new-site")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertTrue(out["created"])
        saved = self.saved("new-site")
        self.assertEqual(saved["customer"], "Acme Oy")
        self.assertIn("acme/new-site", saved["match_terms"])
        self.assertIn("new-site", saved["match_terms"])

    def test_refuses_broad_hosts_and_bad_values(self):
        for args in (
            ("--url-key", "google.com"),
            ("--url-key", "not a host"),
            ("--repo", "just-a-name"),
            (),
        ):
            result = self.run_cli(*args, "kettu-portal")
            self.assertNotEqual(result.exit_code, 0, msg=f"{args}: {result.output}")
        self.assertEqual(self.backups(), [])
        # A path under a broad host is specific enough.
        self.assertEqual(self.run_cli("--url-key", "github.com/acme/kettu", "kettu-portal").exit_code, 0)

    def test_customer_without_create_is_refused(self):
        result = self.run_cli("--customer", "Other", "--repo", "acme/x", "kettu-portal")
        self.assertNotEqual(result.exit_code, 0)


class UnmappedRouteTests(unittest.TestCase):
    def setUp(self):
        bridge_unmapped.clear_cache()
        self.calls: list[list[str]] = []
        self.saved = 0

    def runner(self, args):
        self.calls.append(args)
        if args[0] == "review":
            return True, json.dumps({"candidates": [{"url_key": "kettu.dev"}], "new_remote_repositories": []})
        return True, json.dumps({"changed": True, "project": {"name": "x"}})

    def call(self, body):
        return bridge_unmapped.handle_unmapped(
            body,
            runner=self.runner,
            projects_config="/tmp/p.json",
            lock=threading.Lock(),
            on_saved=self.on_saved,
        )

    def on_saved(self):
        self.saved += 1

    def test_show_runs_review_json_once_then_answers_from_memory(self):
        status, answer = self.call({"action": "show"})
        self.assertEqual(status, 200)
        self.assertTrue(answer["ok"])
        self.assertFalse(answer["cached"])
        self.assertEqual(self.calls[0], ["review", "--projects-config", "/tmp/p.json", "--json"])
        _, again = self.call({"action": "show"})
        self.assertTrue(again["cached"])
        self.assertEqual(len(self.calls), 1)
        _, fresh = self.call({"action": "show", "refresh": True})
        self.assertFalse(fresh["cached"])
        self.assertEqual(len(self.calls), 2)

    def test_show_with_dates(self):
        self.call({"action": "show", "from": "2026-12-01", "to": "2026-12-07"})
        self.assertEqual(self.calls[0][-4:], ["--from", "2026-12-01", "--to", "2026-12-07"])
        status, _ = self.call({"action": "show", "from": "2026-12-08", "to": "2026-12-01"})
        self.assertEqual(status, 400)

    def test_apply_builds_argv_and_empties_the_memory(self):
        self.call({"action": "show"})
        status, answer = self.call(
            {"action": "apply", "project": "Kettu portal", "urlKeys": ["kettu.dev"], "repos": ["acme/kettu"],
             "create": True, "customer": "Kettu Oy"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(answer["ok"])
        self.assertEqual(
            self.calls[1],
            ["review-apply", "--config", "/tmp/p.json", "--json", "--url-key", "kettu.dev", "--repo", "acme/kettu",
             "--create", "--customer", "Kettu Oy", "--", "Kettu portal"],
        )
        self.assertEqual(self.saved, 1)
        _, again = self.call({"action": "show"})
        self.assertFalse(again["cached"])

    def test_a_review_that_started_before_a_save_is_not_kept(self):
        def runner(args):
            bridge_unmapped.clear_cache()  # another tab saves while this review runs
            return self.runner(args)

        bridge_unmapped.handle_unmapped(
            {"action": "show"}, runner=runner, projects_config="/tmp/p.json", lock=threading.Lock()
        )
        _, again = self.call({"action": "show"})
        self.assertFalse(again["cached"])

    def test_dry_run_keeps_the_memory(self):
        self.call({"action": "show"})
        self.call({"action": "apply", "project": "x", "repos": ["acme/x"], "dryRun": True})
        self.assertIn("--dry-run", self.calls[1])
        self.assertEqual(self.saved, 0)
        self.assertTrue(self.call({"action": "show"})[1]["cached"])

    def test_bad_requests_run_nothing(self):
        for body in (
            {"action": "drop"},
            {"action": "apply", "project": "x"},
            {"action": "apply", "project": "-x", "repos": ["a/b"]},
            {"action": "apply", "project": "x", "repos": ["--create"]},
            {"action": "apply", "project": "x", "repos": "a/b"},
            {"action": "apply", "project": "x", "repos": ["a/b"], "customer": "C"},
        ):
            status, _ = self.call(body)
            self.assertEqual(status, 400, msg=body)
        self.assertEqual(self.calls, [])

    def test_serve_routes_unmapped_with_its_own_projects_config(self):
        from core.local_bridge import BridgeConfig, handle

        config = BridgeConfig(port=8787, projects_config=Path("/tmp/p.json"), runner=self.runner)
        status, answer = handle("unmapped", {"action": "show"}, config)
        self.assertEqual(status, 200)
        self.assertEqual(answer["data"]["candidates"], [{"url_key": "kettu.dev"}])
        self.assertEqual(self.calls[0][:3], ["review", "--projects-config", "/tmp/p.json"])


if __name__ == "__main__":
    unittest.main()
