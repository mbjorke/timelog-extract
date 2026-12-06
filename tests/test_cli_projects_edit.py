"""Tests for `gittan projects-show` / `gittan projects-set` (prompt-free rule edits)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from typer.testing import CliRunner

from core.cli import app

CONFIG = {
    "worklog": "TIMELOG.md",
    "projects": [
        {
            "name": "kettu-portal",
            "customer": "Kettu Logistics Oy",
            "default_client": "Kettu Logistics Oy",
            "match_terms": ["kettu-portal", "kettu"],
            "nocfo_contact_id": 11,
            "nocfo_product_id": 22,
            "my_own_note": "keep me",
        },
        {"name": "saimaa-site", "customer": "Saimaa Studio Oy", "match_terms": ["saimaa"]},
    ],
}


class ProjectsEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timelog_projects.json"
        self.path.write_text(json.dumps(CONFIG), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        return CliRunner().invoke(app, [*args, "--config", str(self.path)])

    def saved(self, name="kettu-portal"):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return next(p for p in data["projects"] if p["name"] == name)

    def backups(self):
        return list(Path(self.tmp.name).glob("timelog_projects.backup.*.json"))

    def test_show_json_lists_rules_and_nocfo_ids(self):
        result = self.run_cli("projects-show", "--json")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertEqual(out["projects"][0]["match_terms"], ["kettu-portal", "kettu"])
        self.assertEqual(out["projects"][0]["nocfo_contact_id"], 11)
        self.assertNotIn("my_own_note", out["projects"][0])

    def test_add_and_remove_terms_keeps_other_keys(self):
        result = self.run_cli("projects-set", "kettu-portal", "--add-term", " Kettu  Meet ", "--remove-term", "KETTU")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        saved = self.saved()
        self.assertEqual(saved["match_terms"], ["kettu-portal", "kettu meet"])
        self.assertEqual(saved["my_own_note"], "keep me")
        self.assertEqual(saved["nocfo_product_id"], 22)
        self.assertEqual(len(self.backups()), 1)

    def test_customer_change_moves_default_client_along(self):
        self.run_cli("projects-set", "kettu-portal", "--customer", "Kettu Group Oy")
        saved = self.saved()
        self.assertEqual((saved["customer"], saved["default_client"]), ("Kettu Group Oy", "Kettu Group Oy"))

    def test_set_and_clear_nocfo_ids(self):
        self.run_cli("projects-set", "saimaa-site", "--nocfo-contact-id", "187", "--nocfo-product-id", "20")
        self.assertEqual((self.saved("saimaa-site")["nocfo_contact_id"], self.saved("saimaa-site")["nocfo_product_id"]), (187, 20))
        self.run_cli("projects-set", "saimaa-site", "--nocfo-contact-id", "none")
        self.assertNotIn("nocfo_contact_id", self.saved("saimaa-site"))

    def test_comma_separated_terms_are_kept(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["projects"].append({"name": "Project  Alpha", "match_terms": "alpha, weekly  meeting", "tracked_urls": "alpha.example"})
        self.path.write_text(json.dumps(data), encoding="utf-8")
        shown = json.loads(self.run_cli("projects-show", "--json").output)["projects"][2]
        self.assertEqual((shown["match_terms"], shown["tracked_urls"]), (["alpha", "weekly  meeting"], ["alpha.example"]))
        result = self.run_cli("projects-set", "project alpha", "--add-term", "beta", "--remove-term", "weekly meeting")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertEqual(self.saved("Project  Alpha")["match_terms"], ["alpha", "beta"])

    def test_add_term_differing_only_in_inner_spaces_is_added(self):
        self.run_cli("projects-set", "saimaa-site", "--add-term", "weekly  meeting")
        self.run_cli("projects-set", "saimaa-site", "--add-term", "weekly meeting")
        # --add-term collapses spaces, so the first stored "weekly meeting" too
        self.assertEqual(self.saved("saimaa-site")["match_terms"], ["saimaa", "weekly meeting"])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["projects"][1]["match_terms"] = ["saimaa", "weekly  meeting"]
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.run_cli("projects-set", "saimaa-site", "--add-term", "weekly meeting")
        self.assertEqual(self.saved("saimaa-site")["match_terms"], ["saimaa", "weekly  meeting", "weekly meeting"])

    def test_default_client_follows_when_customer_was_implicit(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["projects"].append({"name": "solo", "default_client": "solo", "match_terms": ["solo"]})
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.run_cli("projects-set", "solo", "--customer", "Solo Oy")
        self.assertEqual(self.saved("solo")["default_client"], "Solo Oy")

    def test_dry_run_writes_nothing(self):
        before = self.path.read_text(encoding="utf-8")
        result = self.run_cli("projects-set", "kettu-portal", "--add-term", "new", "--dry-run", "--json")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertTrue(out["changed"])
        self.assertIn("new", out["project"]["match_terms"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.backups(), [])

    def test_no_change_writes_no_backup(self):
        result = self.run_cli("projects-set", "kettu-portal", "--add-term", "kettu")
        self.assertIn("No change", result.output)
        self.assertEqual(self.backups(), [])

    def test_unknown_project_exits_2(self):
        result = self.run_cli("projects-set", "nope", "--add-term", "x")
        self.assertEqual(result.exit_code, 2)

    def test_refuses_bad_input(self):
        cases = [
            ("kettu-portal",),  # nothing to change
            ("kettu-portal", "--nocfo-contact-id", "-1"),
            ("kettu-portal", "--nocfo-product-id", "abc"),
            ("kettu-portal", "--customer", "  "),
            ("kettu-portal", "--add-term", "  "),
            ("saimaa-site", "--remove-term", "saimaa"),  # would leave no terms
        ]
        before = self.path.read_text(encoding="utf-8")
        for args in cases:
            result = self.run_cli("projects-set", *args)
            self.assertNotEqual(result.exit_code, 0, msg=f"{args}: {result.output}")
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
