"""Handling sorting rules by chat: why hours landed there, what a change moves, saving it.

The runner reads a browser history with the real collector and the rules file it is
given, so a preview here moves hours the way a report would.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from chrome_test_support import EPOCH_DELTA_US, insert_visit, make_chrome_db

from collectors.chrome import chrome_history_path, collect_chrome
from core import bridge_report_cache
from core.config import normalize_profile
from core.domain import classify_project
from core.mcp_rules import _address, _title
from core.mcp_tools import McpConfig, build_server
from core.reported_time import ReportedTimeRecord, append_record
from core.truth_payload import _serialize_event

DAY = "2026-11-05"
CONFIG = {
    "custom": "kept",
    "projects": [
        {
            "name": "northwind-web", "customer": "Northwind", "match_terms": ["northwind", "db-main"],
            "tracked_urls": ["supabase.com", "https://supabase.com/dashboard/"],
        },
        {"name": "atlas-shop", "customer": "Atlas", "match_terms": ["atlas studio"], "note": "kept too"},
    ],
}
# (hour, address, title)
VISITS = [
    (9, "https://supabase.com/dashboard/project/abc", "shop-prod | Atlas Studio | Supabase"),
    (10, "https://supabase.com/dashboard/project/xyz", "db-main | Supabase"),
    (11, "https://northwind.example/admin", "Orders"),
    (12, "https://post.northwind.example/webmail/inbox", "Your offer is too high"),
]
MOVE = [{"project": "northwind-web", "remove_words": ["db-main"]}, {"project": "atlas-shop", "add_words": ["DB-main"]}]


def report_for(config_path: str, home: Path) -> dict:
    """The day as the real Chrome collector sorts it with these rules, one hour per page."""
    payload = json.loads(Path(config_path).read_text(encoding="utf-8"))
    profiles = [normalize_profile(p) for p in payload["projects"]]
    start = datetime(2026, 11, 5, tzinfo=timezone.utc)
    events = collect_chrome(
        profiles, start, start + timedelta(days=1), 0, home, EPOCH_DELTA_US,
        lambda text, known: classify_project(text, known, "Uncategorized"),
        lambda source, ts, detail, project, anchors=None: {
            "source": source, "timestamp": ts, "detail": detail, "project": project, "anchors": anchors or {},
        },
    )
    return {"days": {DAY: {"sessions": [
        {
            "id": str(event["timestamp"]), "start_local": event["timestamp"].isoformat(), "hours_estimated": 1.0,
            "project_hours": {event["project"]: 1.0}, "events": [_serialize_event(event, redact_chrome_raw_json=True)],
        }
        for event in events
    ]}}}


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
        browser = tempfile.TemporaryDirectory()
        self.addCleanup(browser.cleanup)
        history = chrome_history_path(Path(browser.name))
        history.parent.mkdir(parents=True)
        make_chrome_db(history)
        for hour, url, title in VISITS:
            insert_visit(history, url, title, datetime(2026, 11, 5, hour, tzinfo=timezone.utc))
        self.runs = []

        def runner(args):
            self.runs.append(args)
            return True, json.dumps(report_for(args[args.index("--projects-config") + 1], Path(browser.name)))

        bridge_report_cache.clear(None)
        self.addCleanup(bridge_report_cache.clear, None)
        self.config = McpConfig(self.path, self.home, runner, lambda *_: [])
        self.server = build_server(self.config)

    def call(self, tool, /, fails=False, **args):
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        self.assertEqual(answer["result"]["isError"], fails, answer)
        return answer["result"]["structuredContent"]

    def rules(self, project):
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return next(p for p in payload["projects"] if p["name"] == project)

    def preview(self, *changes, **options):
        return self.call("gittan_preview_rule_change", period=DAY, changes=list(changes), **options)

    # --- explaining ---

    def test_a_shared_dashboard_is_pointed_out_without_being_asked_about(self):
        problems = self.call("gittan_sorting_rules")["problems"]
        self.assertEqual({(p["problem"], *p["projects"]) for p in problems}, {("too_broad", "northwind-web")})

    def test_a_tool_as_a_projects_word_is_warned_about_before_it_is_saved(self):
        [problem] = self.preview({"project": "atlas-shop", "add_words": ["supabase"]})["new_problems"]
        self.assertEqual((problem["problem"], problem["rule"]), ("too_broad", "supabase"))

    def test_the_same_address_on_two_customers_is_pointed_out(self):
        self.preview_and_save({"project": "atlas-shop", "add_web_addresses": ["supabase.com/dashboard"]})
        problems = self.call("gittan_sorting_rules", name="atlas")["problems"]
        self.assertIn("on_two_customers", {p["problem"] for p in problems})

    def test_a_customers_name_in_the_title_beats_a_shared_tool_listed_twice(self):
        hours = {p["project"]: p["hours"] for p in self.call("gittan_report", period=DAY)["projects"]}
        self.assertEqual(hours, {"northwind-web": 3.0, "atlas-shop": 1.0})

    def test_why_names_the_rules_that_fit(self):
        out = self.call("gittan_explain_hours", period=DAY, name="northwind")
        rules = {rule["rule"] for row in out["projects"][0]["why"] for rule in row["rules"]}
        self.assertTrue({"northwind", "db-main"} <= rules, rules)
        self.assertNotIn("Orders", json.dumps(out))

    def test_titles_come_on_request_but_never_addresses_or_mail(self):
        out = json.dumps(self.call("gittan_explain_hours", period=DAY, name="northwind", include_titles=True))
        self.assertIn("Orders", out)
        self.assertNotIn("project/xyz", out)
        self.assertNotIn("offer", out)

    def test_a_webmail_page_is_known_by_its_title_too(self):
        self.assertEqual(_title({"source": "Chrome", "detail": "Your offer - me@example.com - Gmail"}), "")

    # --- previewing ---

    def test_a_preview_shows_what_moves_and_changes_nothing(self):
        before = self.path.read_bytes()
        out = self.preview(*MOVE)
        self.assertEqual(
            [(m["from_project"], m["to_project"], m["traces"]) for m in out["moved"]], [("northwind-web", "atlas-shop", 1)]
        )
        self.assertEqual(
            {(h["project"], h["hours_before"], h["hours_after"]) for h in out["hours_that_change"]},
            {("northwind-web", 3.0, 2.0), ("atlas-shop", 1.0, 2.0)},
        )
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.home.iterdir()], [self.path.name])

    def test_a_preview_never_writes_to_the_evidence_store(self):
        self.preview(*MOVE)
        [changed] = [a for a in self.runs if str(self.path) not in a]
        self.assertEqual(changed[-2:], ["--shadow-log", "off"])

    def test_hours_that_would_stop_counting_are_shown(self):
        out = self.preview(MOVE[0])
        self.assertEqual([(m["from_project"], m["to_project"]) for m in out["moved"]], [("northwind-web", None)])
        self.assertIn("no longer counted", out["about_null"])

    def test_approved_hours_are_mentioned_on_either_side(self):
        for project in ("northwind-web", "atlas-shop"):
            record = ReportedTimeRecord(DAY, project, 1.0, "session", "confirmed", [f"{DAY}T1000"])
            with self.subTest(project), tempfile.TemporaryDirectory() as empty, patch.object(self.config, "data_dir", Path(empty)):
                append_record(record, data_dir=Path(empty))
                self.assertIn("Approved hours stay", self.preview(*MOVE)["note"])

    def test_approved_hours_of_a_project_nothing_was_seen_for_are_mentioned(self):
        rest = [{"project": "atlas-shop", "remove_words": ["atlas studio"], "add_words": ["not seen"]}]
        self.preview_and_save(*rest)
        append_record(ReportedTimeRecord(DAY, "atlas-shop", 1.0, "session", "confirmed", ["x"]), data_dir=self.home)
        self.assertIn("Approved hours stay", self.preview(*MOVE)["note"])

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

    def preview_and_save(self, *changes):
        handle = self.preview(*changes)["tool_handle"]
        return self.call("gittan_save_rule_change", tool_handle=handle, answer_quote="yes, move them")

    def test_a_saved_change_counts_at_once_and_keeps_the_rest_of_the_file(self):
        self.call("gittan_report", period=DAY)
        out = self.preview_and_save(*MOVE)
        hours = {p["project"]: p["hours"] for p in self.call("gittan_report", period=DAY)["projects"]}
        self.assertEqual(hours, {"northwind-web": 2.0, "atlas-shop": 2.0})
        self.assertEqual(json.loads(self.path.read_text())["custom"], "kept")
        self.assertEqual(self.rules("atlas-shop")["note"], "kept too")
        self.assertEqual(json.loads((self.home / out["backup"]).read_text()), CONFIG)
        [line] = (self.home / "rule-changes.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(line)["answer_quote"], "yes, move them")

    def test_a_change_can_be_undone_whatever_order_it_was_made_in(self):
        for changes in (
            MOVE,
            [{"project": "northwind-web", "remove_web_addresses": ["supabase.com/dashboard"], "add_words": ["orders"]}],
            [{"project": "northwind-web", "remove_words": ["db-main"]}, {"project": "northwind-web", "add_words": ["db-main", "extra"]}],
            [
                {"project": "northwind-web", "remove_words": ["northwind"]}, {"project": "northwind-web", "add_words": ["northwind"]},
                {"project": "atlas-shop", "add_words": ["extra"]},
            ],
        ):
            with self.subTest(changes):
                self.preview_and_save(*self.preview_and_save(*changes)["undo"])
                for before in CONFIG["projects"]:
                    now = normalize_profile(self.rules(before["name"]))
                    self.assertEqual(now["match_terms"], normalize_profile(before)["match_terms"])
                    self.assertEqual(
                        {_address(u) for u in now["tracked_urls"]}, {_address(u) for u in before.get("tracked_urls", [])}
                    )

    def test_two_apps_that_answer_at_once_do_not_lose_a_change(self):
        other = build_server(McpConfig(self.path, self.home, self.config.runner, lambda *_: []))
        saves = []
        for server, word in ((self.server, "one"), (other, "two")):
            self.server = server
            saves.append((server, self.preview({"project": "atlas-shop", "add_words": [word, "db-main"]})["tool_handle"]))

        def save(server, handle):
            params = {"name": "gittan_save_rule_change", "arguments": {"tool_handle": handle, "answer_quote": "yes"}}
            return server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})["result"]["isError"]

        with ThreadPoolExecutor(2) as pool:
            failed = list(pool.map(lambda pair: save(*pair), saves))
        self.assertEqual(sorted(failed), [False, True])

    def test_rules_stay_when_the_answer_cannot_be_logged(self):
        (self.home / "rule-changes.jsonl").mkdir()
        handle = self.preview(*MOVE)["tool_handle"]
        self.call("gittan_save_rule_change", fails=True, tool_handle=handle, answer_quote="yes")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), CONFIG)

    def test_only_a_previewed_change_of_todays_rules_is_saved(self):
        self.call("gittan_save_rule_change", fails=True, tool_handle="rules-made-up", answer_quote="yes")
        handle = self.preview(*MOVE)["tool_handle"]
        self.call("gittan_save_rule_change", fails=True, tool_handle=handle, answer_quote=" ")
        self.path.write_text(json.dumps({**CONFIG, "custom": "edited elsewhere"}), encoding="utf-8")
        self.call("gittan_save_rule_change", fails=True, tool_handle=handle, answer_quote="yes")
        self.assertNotIn("db-main", self.rules("atlas-shop")["match_terms"])


if __name__ == "__main__":
    unittest.main()
