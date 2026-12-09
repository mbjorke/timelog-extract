"""Tests for `gittan onboard` (first-run setup without prompts) and /__gittan/onboard."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from core.bridge_onboard import apply_args, handle_onboard, status_args
from core.cli import app
from core.onboarding import (
    FirstCustomer,
    LocalRepo,
    OnboardingError,
    apply_first_customer,
    clean_repo,
    customer_slug,
    onboarding_status,
)


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.config = self.home / "timelog_projects.json"
        self.env = patch.dict(os.environ, {"GITTAN_HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def repos(self):
        return [LocalRepo(name="acme-site", slug="acme/acme-site", folder="~/Workspace/acme-site", last_used=1.0)]

    def test_status_on_a_new_machine(self):
        status = onboarding_status(self.config, self.home, repos=self.repos)
        self.assertFalse(status["config_exists"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["projects"], [])
        self.assertEqual(status["repos"][0]["slug"], "acme/acme-site")
        self.assertIsNone(status["repos"][0]["linked_to"])

    def test_apply_creates_config_customer_and_project(self):
        result = apply_first_customer(
            FirstCustomer(customer="Åbo Konsult AB", project="Webbshop", hourly_rate_eur=95, repos=["https://github.com/acme/acme-site.git"], terms=["Acme weekly"]),
            self.config,
            self.home,
        )
        self.assertEqual(result["created"], {"customer": True, "project": True, "config": True})
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        project = saved["projects"][0]
        self.assertEqual((project["name"], project["customer"]), ("Webbshop", "Åbo Konsult AB"))
        self.assertEqual(project["match_terms"], ["webbshop", "acme-site", "acme/acme-site", "acme weekly"])
        text = (self.home / "invoice" / "customers" / "abo-konsult-ab.yaml").read_text(encoding="utf-8")
        self.assertIn("hourly_rate_eur: 95", text)
        self.assertIn("  - Åbo Konsult AB", text)
        status = onboarding_status(self.config, self.home, repos=self.repos)
        self.assertTrue(status["ready"])
        self.assertEqual(status["repos"][0]["linked_to"], "Webbshop")

    def test_running_again_changes_nothing(self):
        req = FirstCustomer(customer="Acme", project="", hourly_rate_eur=90)
        apply_first_customer(req, self.config, self.home)
        again = apply_first_customer(req, self.config, self.home)
        self.assertFalse(again["changed"])
        self.assertEqual(list(self.home.glob("timelog_projects.backup.*")), [])

    def test_existing_customer_and_project_are_reused_with_backup(self):
        self.config.write_text(json.dumps({"projects": [{"name": "Site", "customer": "Site", "match_terms": ["site"]}], "keep": 1}), encoding="utf-8")
        folder = self.home / "invoice" / "customers"
        folder.mkdir(parents=True)
        (folder / "acme.yaml").write_text("# mine\ndisplay_name: Acme Oy\ngittan_customer_keys:\n  - acme\n", encoding="utf-8")
        result = apply_first_customer(FirstCustomer(customer="ACME", project="site", hourly_rate_eur=80), self.config, self.home)
        self.assertEqual(result["created"], {"customer": False, "project": False, "config": False})
        self.assertEqual(result["customer"]["slug"], "acme")
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved["keep"], 1)
        self.assertEqual(saved["projects"][0]["customer"], "ACME")
        self.assertEqual(len(list(self.home.glob("timelog_projects.backup.*"))), 1)
        text = (folder / "acme.yaml").read_text(encoding="utf-8")
        self.assertIn("# mine", text)
        self.assertIn("hourly_rate_eur: 80", text)
        self.assertEqual(len(list((folder / ".backup").glob("*.yaml"))), 1)

    def test_project_customer_spelling_is_a_key(self):
        self.config.write_text(json.dumps({"projects": [{"name": "Site", "customer": "ACME", "match_terms": ["site"]}]}), encoding="utf-8")
        apply_first_customer(FirstCustomer(customer="Acme", project="Site", hourly_rate_eur=80), self.config, self.home)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["projects"][0]["customer"], "ACME")
        text = (self.home / "invoice" / "customers" / "acme.yaml").read_text(encoding="utf-8")
        self.assertIn("  - Acme\n  - ACME", text)
        self.assertTrue(onboarding_status(self.config, self.home, repos=None)["ready"])

    def test_string_match_terms_are_kept(self):
        self.config.write_text(json.dumps({"projects": [{"name": "Site", "customer": "Acme", "match_terms": "alpha, weekly meeting"}]}), encoding="utf-8")
        apply_first_customer(FirstCustomer(customer="Acme", project="Site", hourly_rate_eur=80), self.config, self.home)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["projects"][0]["match_terms"], "alpha, weekly meeting")
        apply_first_customer(FirstCustomer(customer="Acme", project="Site", terms=["gamma"]), self.config, self.home)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["projects"][0]["match_terms"], ["alpha", "weekly meeting", "gamma"])

    def test_names_with_the_same_slug_stay_separate(self):
        apply_first_customer(FirstCustomer(customer="株式会社", project="A", hourly_rate_eur=80), self.config, self.home)
        apply_first_customer(FirstCustomer(customer="有限会社", project="B", hourly_rate_eur=50), self.config, self.home)
        folder = self.home / "invoice" / "customers"
        self.assertEqual(sorted(p.name for p in folder.glob("*.yaml")), ["customer-2.yaml", "customer.yaml"])
        self.assertIn("hourly_rate_eur: 80", (folder / "customer.yaml").read_text(encoding="utf-8"))

    def test_disabled_project_is_not_ready_and_claims_no_repo(self):
        apply_first_customer(FirstCustomer(customer="Acme", project="", hourly_rate_eur=90, repos=["acme/acme-site"]), self.config, self.home)
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        saved["projects"][0]["enabled"] = False
        self.config.write_text(json.dumps(saved), encoding="utf-8")
        status = onboarding_status(self.config, self.home, repos=self.repos)
        self.assertFalse(status["ready"])
        self.assertIsNone(status["repos"][0]["linked_to"])

    def test_dry_run_writes_nothing(self):
        result = apply_first_customer(FirstCustomer(customer="Acme", project="", hourly_rate_eur=90), self.config, self.home, dry_run=True)
        self.assertTrue(result["changed"])
        self.assertFalse(self.config.exists())
        self.assertFalse((self.home / "invoice").exists())

    def test_refuses_bad_values(self):
        for req in (
            FirstCustomer(customer=" ", project=""),
            FirstCustomer(customer="Acme", project="", hourly_rate_eur=-1),
            FirstCustomer(customer="Acme", project="", repos=["../etc"]),
            FirstCustomer(customer="Acme", project="", repos=["/etc/passwd"]),
            FirstCustomer(customer="Acme", project="", repos=["acme/.."]),
            FirstCustomer(customer="Acme", project="", repos=["-bad/repo"]),
            FirstCustomer(customer="Acme", project="", repos=["acme/-repo"]),
            FirstCustomer(customer="Acme", project="", repos=["acme/a/b"]),
            FirstCustomer(customer="Acme", project="", terms=["ab"]),
            FirstCustomer(customer="--json", project=""),
        ):
            with self.assertRaises(OnboardingError):
                apply_first_customer(req, self.config, self.home)
        self.assertFalse(self.config.exists())

    def test_clean_repo_accepts_generic_valid_github_names(self):
        for raw, expected in (
            ("acme/docs", "acme/docs"),
            ("acme/auth", "acme/auth"),
            ("acme/report", "acme/report"),
            ("acme/.github", "acme/.github"),
            ("https://github.com/acme/docs.git/", "acme/docs"),
            ("git@github.com:acme/auth.git", "acme/auth"),
        ):
            self.assertEqual(clean_repo(raw), expected)
        result = apply_first_customer(
            FirstCustomer(customer="Acme", project="Docs", hourly_rate_eur=90, repos=["acme/docs", "acme/auth", "acme/report"]),
            self.config,
            self.home,
        )
        self.assertIn("acme/docs", result["project"]["match_terms"])
        self.assertIn("acme/auth", result["project"]["match_terms"])
        self.assertIn("acme/report", result["project"]["match_terms"])

    def test_status_links_project_name_default_and_exact_slug_priority(self):
        self.config.write_text(
            json.dumps(
                {
                    "projects": [
                        {"name": "project-alpha"},
                        {"name": "project-beta", "match_terms": ["beta-term"]},
                        {"name": "opt-out-repo", "match_terms": []},
                        {"name": "First", "match_terms": ["api"]},
                        {"name": "Second", "match_terms": ["otherco/api"]},
                    ]
                }
            ),
            encoding="utf-8",
        )

        def fake_repos():
            return [
                LocalRepo(name="project-alpha", slug="acme/project-alpha", folder="~/code/project-alpha", last_used=5.0),
                LocalRepo(name="project-beta", slug="acme/project-beta", folder="~/code/project-beta", last_used=4.0),
                LocalRepo(name="opt-out-repo", slug="acme/opt-out-repo", folder="~/code/opt-out-repo", last_used=3.0),
                LocalRepo(name="api", slug="otherco/api", folder="~/code/otherco-api", last_used=2.0),
                LocalRepo(name="api", slug="firstco/api", folder="~/code/firstco-api", last_used=1.0),
            ]

        status = onboarding_status(self.config, self.home, repos=fake_repos)
        linked = {r["slug"]: r["linked_to"] for r in status["repos"]}
        self.assertEqual(linked["acme/project-alpha"], "project-alpha")
        self.assertEqual(linked["acme/project-beta"], "project-beta")
        self.assertIsNone(linked["acme/opt-out-repo"])
        self.assertEqual(linked["otherco/api"], "Second")
        self.assertEqual(linked["firstco/api"], "First")

    def test_status_handles_non_list_projects_without_crashing(self):
        for bad in ({"projects": None}, {"projects": 42}):
            self.config.write_text(json.dumps(bad), encoding="utf-8")
            status = onboarding_status(self.config, self.home, repos=None)
            self.assertEqual(status["projects"], [])
            self.assertFalse(status["ready"])
            self.assertTrue(any("'projects' must be a list" in p for p in status["problems"]))

    def test_cli_plain_text_shows_config_problems(self):
        self.config.write_text("{not valid json", encoding="utf-8")
        runner = CliRunner()
        out = runner.invoke(app, ["onboard", "--no-repos", "--config", str(self.config)])
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertIn("Projects: 0", out.output)
        self.assertIn("Problem:", out.output)
        self.assertIn(self.config.name, out.output)
        self.assertNotIn("Next: gittan onboard --customer", out.output)

    def test_slug(self):
        self.assertEqual(customer_slug("Åbo Konsult AB"), "abo-konsult-ab")
        self.assertEqual(customer_slug("株式会社"), "customer")

    def test_cli_json(self):
        runner = CliRunner()
        out = runner.invoke(app, ["onboard", "--json", "--no-repos", "--config", str(self.config)])
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertFalse(json.loads(out.output)["ready"])
        out = runner.invoke(app, ["onboard", "--json", "--config", str(self.config), "--customer", "Acme", "--hourly-rate", "95,5"])
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertEqual(json.loads(out.output)["customer"]["hourly_rate_eur"], 95.5)
        out = runner.invoke(app, ["onboard", "--config", str(self.config), "--project", "x"])
        self.assertNotEqual(out.exit_code, 0)


class BridgeOnboardTests(unittest.TestCase):
    def test_args(self):
        self.assertEqual(status_args({}), ["onboard", "--json"])
        self.assertEqual(status_args({"repos": False}), ["onboard", "--json", "--no-repos"])
        self.assertEqual(
            apply_args({"customer": "Acme", "project": "Site", "hourlyRate": 95, "repos": ["a/b"], "terms": ["acme"], "dryRun": True}),
            ["onboard", "--json", "--customer", "Acme", "--project", "Site", "--hourly-rate", "95.00", "--repo", "a/b", "--term", "acme", "--dry-run"],
        )

    def test_refuses_option_injection_and_bad_bodies(self):
        lock = threading.Lock()
        runner = lambda args: (_ for _ in ()).throw(AssertionError("must not run"))  # noqa: E731
        for body in (
            {"action": "nope"},
            {"action": "apply", "customer": "--config=/etc/x"},
            {"action": "apply", "customer": "Acme", "repos": ["--dry-run"]},
            {"action": "apply", "customer": "Acme", "hourlyRate": "95"},
            {"action": "apply", "customer": "Acme", "hourlyRate": True},
            {"action": "apply", "customer": "Acme", "hourlyRate": 95.555},
            {"action": "apply", "customer": "Acme", "hourlyRate": float("inf")},
            {"action": "apply", "customer": "Acme", "hourlyRate": float("nan")},
            {"action": "apply", "customer": "Acme", "dryRun": "true"},
            {"action": "apply", "customer": "Acme", "dryRun": 1},
            {"action": "apply", "customer": "Acme", "dryRun": None},
            {"action": "apply", "customer": "Acme\nx"},
        ):
            status, _ = handle_onboard(body, runner=runner, projects_config="/c.json", lock=lock)
            self.assertEqual(status, 400, body)

    def test_args_accepts_explicit_false_dry_run_and_two_decimal_rate(self):
        self.assertEqual(
            apply_args({"customer": "Acme", "hourlyRate": 95.55, "dryRun": False}),
            ["onboard", "--json", "--customer", "Acme", "--hourly-rate", "95.55"],
        )

    def test_apply_clears_report_cache_only_on_real_change(self):
        calls, saved = [], []

        def runner(args):
            calls.append(args)
            return True, json.dumps({"changed": True})

        lock = threading.Lock()
        handle_onboard({"action": "apply", "customer": "Acme", "dryRun": True}, runner=runner, projects_config="/c.json", lock=lock, on_saved=lambda: saved.append(1))
        self.assertEqual(saved, [])
        status, answer = handle_onboard({"action": "apply", "customer": "Acme"}, runner=runner, projects_config="/c.json", lock=lock, on_saved=lambda: saved.append(1))
        self.assertEqual((status, answer["ok"], saved), (200, True, [1]))
        self.assertEqual(calls[-1][:3], ["onboard", "--config", "/c.json"])

    def test_route_is_wired(self):
        from core.local_bridge import BridgeConfig, handle

        config = BridgeConfig(port=8787, projects_config=Path("/c.json"), allowed_origins=frozenset(), runner=lambda a: (True, '{"ready": false}'))
        status, answer = handle("onboard", {"action": "status"}, config)
        self.assertEqual((status, answer["data"]), (200, {"ready": False}))


if __name__ == "__main__":
    unittest.main()
