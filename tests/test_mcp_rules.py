"""Handling sorting rules by chat: why hours landed there, what a change moves, saving it.

The runner sorts fixed page visits with the real matcher and the rules file it is
given, so a preview here moves hours the way a report would.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import bridge_report_cache
from core.config import normalize_profile
from core.domain import classify_project
from core.mcp_rules import _title
from core.mcp_tools import McpConfig, build_server
from core.reported_time import ReportedTimeRecord, append_record
from core.rule_explain import matching_rules

DAY = "2026-11-05"
CONFIG = {
    "custom": "kept",
    "projects": [
        {"name": "northwind-web", "customer": "Northwind", "match_terms": ["northwind"], "tracked_urls": ["https://supabase.com/dashboard/"]},
        {"name": "atlas-shop", "customer": "Atlas", "match_terms": ["atlas studio"], "note": "kept too"},
    ],
}
# (clock, address, title)
VISITS = [
    ("09:00", "https://supabase.com/dashboard/project/abc", "shop-prod | Atlas Studio | Supabase"),
    ("10:00", "https://supabase.com/dashboard/project/xyz", "db-main | Supabase"),
    ("11:00", "https://northwind.example/admin", "Orders"),
]


def report_for(config_path: str) -> dict:
    payload = json.loads(Path(config_path).read_text(encoding="utf-8"))
    profiles = [normalize_profile(p) for p in payload["projects"]]
    sessions = []
    for clock, url, title in VISITS:
        rules = matching_rules(f"{url} {title}", profiles)
        if not rules:
            continue  # pages that fit no rule are never read
        project = classify_project(f"{url} {title}", profiles, "Uncategorized")
        sessions.append({
            "id": clock, "start_local": f"{DAY}T{clock}:00+02:00", "hours_estimated": 1.0, "project_hours": {project: 1.0},
            "events": [{"source": "Chrome", "timestamp": f"{DAY}T{clock}:00Z", "detail": title, "project": project, "rules": rules}],
        })
    return {"days": {DAY: {"sessions": sessions}}}


class McpRulesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"GITTAN_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = self.home / "timelog_projects.json"
        self.path.write_text(json.dumps(CONFIG), encoding="utf-8")
        self.runs = []

        def runner(args):
            self.runs.append(args)
            return True, json.dumps(report_for(args[args.index("--projects-config") + 1]))

        bridge_report_cache.clear(None)
        self.addCleanup(bridge_report_cache.clear, None)
        self.server = build_server(McpConfig(self.path, self.home, runner, lambda *_: []))

    def call(self, tool, /, fails=False, **args):
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        self.assertEqual(answer["result"]["isError"], fails, answer)
        return answer["result"]["structuredContent"]

    def rules(self, project):
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return next(p for p in payload["projects"] if p["name"] == project)

    def preview(self, **change):
        return self.call("gittan_preview_rule_change", period=DAY, changes=[change])

    # --- explaining ---

    def test_a_shared_dashboard_is_pointed_out_without_being_asked_about(self):
        [problem] = self.call("gittan_sorting_rules")["problems"]
        self.assertEqual((problem["problem"], problem["projects"]), ("too_broad", ["northwind-web"]))

    def test_a_tool_as_a_projects_word_is_warned_about_before_it_is_saved(self):
        [problem] = self.preview(project="atlas-shop", add_words=["supabase"])["new_problems"]
        self.assertEqual((problem["problem"], problem["rule"]), ("too_broad", "supabase"))

    def test_the_same_address_on_two_customers_is_pointed_out(self):
        self.preview_and_save(project="atlas-shop", add_web_addresses=["supabase.com/dashboard"])
        problems = self.call("gittan_sorting_rules", name="atlas")["problems"]
        self.assertIn("on_two_customers", {p["problem"] for p in problems})

    def test_why_names_the_rule_and_says_when_it_is_shaky(self):
        out = self.call("gittan_explain_hours", period=DAY, name="northwind")
        why = {row["rules"][0]["kind"]: row for row in out["projects"][0]["why"]}
        self.assertIn("may be wrong", why["broad_web_address"]["because"])
        self.assertEqual(why["word"]["rules"][0]["rule"], "northwind")
        self.assertNotIn("db-main", json.dumps(out))

    def test_titles_come_on_request_and_addresses_never(self):
        out = json.dumps(self.call("gittan_explain_hours", period=DAY, name="northwind", include_titles=True))
        self.assertIn("db-main", out)
        self.assertNotIn("project/xyz", out)

    def test_a_webmail_tab_does_not_show_its_subject(self):
        self.assertEqual(_title({"source": "Chrome", "detail": "Your offer - me@example.com - Gmail"}), "")

    # --- previewing ---

    def test_a_preview_shows_what_moves_and_changes_nothing(self):
        before = self.path.read_bytes()
        out = self.preview(project="atlas-shop", add_words=["db-main"])
        self.assertEqual(
            [(m["from_project"], m["to_project"], m["traces"]) for m in out["moved"]], [("northwind-web", "atlas-shop", 1)]
        )
        self.assertEqual(
            {(h["project"], h["hours_before"], h["hours_after"]) for h in out["hours_that_change"]},
            {("northwind-web", 2.0, 1.0), ("atlas-shop", 1.0, 2.0)},
        )
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.home.iterdir()], [self.path.name])

    def test_a_preview_never_writes_to_the_evidence_store(self):
        self.preview(project="atlas-shop", add_words=["db-main"])
        [changed] = [a for a in self.runs if str(self.path) not in a]
        self.assertEqual(changed[-2:], ["--shadow-log", "off"])

    def test_hours_that_would_stop_counting_are_shown(self):
        out = self.preview(project="northwind-web", remove_web_addresses=["supabase.com/dashboard"])
        self.assertEqual([(m["from_project"], m["to_project"]) for m in out["moved"]], [("northwind-web", None)])
        self.assertIn("no longer counted", out["about_null"])

    def test_approved_hours_are_mentioned(self):
        append_record(ReportedTimeRecord(DAY, "northwind-web", 2.0, "session", "confirmed", [f"{DAY}T1000"]), data_dir=self.home)
        out = self.preview(project="atlas-shop", add_words=["db-main"])
        self.assertIn("Approved hours stay", out["note"])

    def test_changes_that_make_no_sense_are_refused(self):
        for change in (
            {"project": "nobody", "add_words": ["word"]},
            {"project": "atlas-shop"},
            {"project": "atlas-shop", "add_words": ["a"]},
            {"project": "atlas-shop", "add_words": ["atlas studio"]},
            {"project": "atlas-shop", "remove_words": ["never there"]},
            {"project": "atlas-shop", "add_web_addresses": ["not an address"]},
        ):
            with self.subTest(change):
                self.call("gittan_preview_rule_change", fails=True, period=DAY, changes=[change])
        self.assertEqual(self.runs, [])

    # --- saving ---

    def preview_and_save(self, **change):
        handle = self.preview(**change)["tool_handle"]
        return self.call("gittan_save_rule_change", tool_handle=handle, answer_quote="yes, move them")

    def test_a_saved_change_counts_at_once_and_keeps_the_rest_of_the_file(self):
        self.call("gittan_report", period=DAY)
        out = self.preview_and_save(project="atlas-shop", add_words=["DB-main"])
        hours = {p["project"]: p["hours"] for p in self.call("gittan_report", period=DAY)["projects"]}
        self.assertEqual(hours, {"northwind-web": 1.0, "atlas-shop": 2.0})
        self.assertEqual(json.loads(self.path.read_text())["custom"], "kept")
        self.assertEqual(self.rules("atlas-shop")["note"], "kept too")
        self.assertEqual(json.loads((self.home / out["backup"]).read_text()), CONFIG)
        [line] = (self.home / "rule-changes.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(line)["answer_quote"], "yes, move them")

    def test_a_change_can_be_undone(self):
        change = {"project": "northwind-web", "remove_web_addresses": ["supabase.com/dashboard"], "add_words": ["orders"]}
        [undo] = self.preview_and_save(**change)["undo"]
        self.preview_and_save(**undo)
        self.assertEqual(
            normalize_profile(self.rules("northwind-web")), normalize_profile({**CONFIG["projects"][0], "tracked_urls": ["supabase.com/dashboard"]})
        )

    def test_only_a_previewed_change_of_todays_rules_is_saved(self):
        self.call("gittan_save_rule_change", fails=True, tool_handle="rules-made-up", answer_quote="yes")
        handle = self.preview(project="atlas-shop", add_words=["db-main"])["tool_handle"]
        self.call("gittan_save_rule_change", fails=True, tool_handle=handle, answer_quote=" ")
        self.path.write_text(json.dumps({**CONFIG, "custom": "edited elsewhere"}), encoding="utf-8")
        self.call("gittan_save_rule_change", fails=True, tool_handle=handle, answer_quote="yes")
        self.assertNotIn("db-main", self.rules("atlas-shop")["match_terms"])


if __name__ == "__main__":
    unittest.main()
