"""What an assistant can do through `gittan mcp`, on a fixed report. Behavior from
docs/task-prompts/gittan-mcp-chat-to-invoice-task.md."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core import bridge_report_cache
from core.block_edits import BlockEdit, append_block_edits
from core.bridge_reported import plan_reported
from core.intent_store import read_intents
from core.invoice_lines import without_prices
from core.invoiced_time import Invoiced, InvoicedRow, record_invoiced
from core.mcp_hours import Block, parse_period
from core.mcp_protocol import ToolError
from core.mcp_tools import McpConfig, build_server
from core.nocfo_invoice import NocfoOpRow, record_op
from core.reported_time import (
    ReportedTimeRecord,
    append_record,
    load_records,
    reported_hours_by_project_day,
)

MON, TUE = "2026-11-02", "2026-11-03"
WEEK = f"{MON}..2026-11-08"
CONFIG = {
    "projects": [
        {"name": "alpha-web", "customer": "client-a", "match_terms": ["a"], "nocfo_contact_id": 7, "nocfo_product_id": 8},
        {"name": "alpha-support", "customer": "client-a", "match_terms": ["b"]},
        {"name": "beta-one", "customer": "client-b", "match_terms": ["c"]},
        {"name": "beta-two", "match_terms": ["d"]},
    ]
}
CUSTOMER = "display_name: Client A Ltd\ngittan_customer_keys:\n  - client-a\ninvoiced_ledger_ids:\n  - inv-2026-10\n"


def _session(day, clock, hours, split, title="", source="Claude Code CLI"):
    lead = max(split, key=split.get)
    return {
        "id": f"{day}-{clock}", "day": day, "start_local": f"{day}T{clock}:00+02:00",
        "hours_estimated": hours, "projects": list(split), "project_hours": split,
        "events": [{"source": source, "project": lead, "detail": "secret detail", "anchors": {"label": title}}],
    }


class McpToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, {"GITTAN_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        config = self.home / "timelog_projects.json"
        config.write_text(json.dumps(CONFIG), encoding="utf-8")
        customers = self.home / "invoice" / "customers"
        customers.mkdir(parents=True)
        (customers / "client-a.yaml").write_text(CUSTOMER, encoding="utf-8")
        self.days = {
            MON: [
                _session(MON, "09:00", 2.0, {"alpha-web": 1.5, "beta-one": 0.5}, "Search page"),
                _session(MON, "13:00", 1.5, {"alpha-web": 1.5}, "Inbox subject", source="Apple Mail"),
            ],
            TUE: [_session(TUE, "10:00", 1.0, {"beta-one": 1.0}), _session(TUE, "15:00", 0.5, {"Uncategorized": 0.5})],
        }
        self.runs = []

        def runner(args):
            self.runs.append(args)
            start, end = args[args.index("--from") + 1], args[args.index("--to") + 1]
            days = {d: {"sessions": s} for d, s in self.days.items() if start <= d <= end}
            return True, json.dumps({"days": days})

        def collector(_profiles, _start, _end):
            return [{
                "source": "Claude Desktop", "timestamp": datetime.now(timezone.utc) - timedelta(hours=1),
                "detail": "x", "project": "Uncategorized", "anchors": {"session": "chat-1", "label": "A quote"},
            }]

        bridge_report_cache.clear(None)
        self.addCleanup(bridge_report_cache.clear, None)
        self.config = McpConfig(config, self.home, runner, collector)
        self.server = build_server(self.config)

    def call(self, tool, /, fails=False, **args):
        answer = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        self.assertEqual(answer["result"]["isError"], fails, answer)
        return answer["result"]["structuredContent"]

    def confirm(self, *targets, quote="yes, that is right", **kwargs):
        rows = [{"tool_handle": h, "action": a, **({"hours": hours} if hours else {})} for h, a, hours in targets]
        return self.call("gittan_reported_confirm", targets=rows, answer_quote=quote, **kwargs)

    # --- reading ---

    def test_report_counts_a_session_for_its_lead_project_like_the_web_view(self):
        out = self.call("gittan_report", period=WEEK)
        self.assertEqual({p["project"]: p["hours"] for p in out["projects"]}, {"alpha-web": 3.5, "beta-one": 1.0, "Uncategorized": 0.5})
        self.assertEqual(out["observed_hours"], 5.0)
        self.assertEqual(out["next_action"], "gittan_reported_proposals")
        self.assertNotIn("secret detail", json.dumps(out))
        self.assertNotIn("Search page", json.dumps(out))

    def test_titles_come_on_request_and_never_from_mail(self):
        out = self.call("gittan_report", period=WEEK, name="alpha-web", include_titles=True)
        self.assertEqual(out["projects"][0]["days"][0]["titles"], ["Search page"])

    def test_a_customer_is_found_by_its_display_name_and_covers_its_projects(self):
        out = self.call("gittan_report", period=WEEK, name="client a ltd")
        self.assertEqual([p["project"] for p in out["projects"]], ["alpha-web"])
        self.assertEqual(out["projects"][0]["customer"], "Client A Ltd")

    def test_a_name_that_fits_two_projects_returns_both_and_writes_nothing(self):
        out = self.call("gittan_invoice_basis", fails=True, customer="beta", period="2026-11")
        self.assertEqual(out["candidates"], ["beta-one", "beta-two"])
        self.assertEqual(load_records(data_dir=self.home), [])

    def test_old_hours_come_with_a_warning_unless_gittan_keeps_the_log(self):
        self.config.projects_config.write_text(json.dumps({**CONFIG, "shadow_log": "off"}), encoding="utf-8")
        for tool in ("gittan_report", "gittan_reported_proposals"):
            self.assertIn("too low", self.call(tool, period=WEEK)["warning"])
            self.assertNotIn("warning", self.call(tool, period="today"))
        # On, but the log began long after the week: what the apps had deleted by then is not in it.
        self.config.projects_config.write_text(json.dumps(CONFIG), encoding="utf-8")
        self.assertIn("had not started", self.call("gittan_report", period=WEEK)["warning"])
        for captured, warned in (("2999-01-01", True), (MON, False)):
            store = self.home / "evidence" / "events" / "2026-11.jsonl"
            store.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(json.dumps({"captured_at": f"{captured}T09:00:00+00:00"}) + "\n", encoding="utf-8")
            self.assertEqual("warning" in self.call("gittan_report", period=WEEK), warned, captured)

    def test_the_same_period_is_read_once(self):
        self.call("gittan_report", period=WEEK)
        self.call("gittan_reported_proposals", period=WEEK)
        self.assertEqual(len(self.runs), 1)

    # --- approving ---

    def test_chats_without_a_project_come_before_approval(self):
        out = self.call("gittan_reported_proposals", period=WEEK)
        self.assertEqual((out["chats_without_project"], out["next_action"]), (1, "gittan_pending_sessions"))
        self.assertTrue(out["waiting"])
        self.config.collector = lambda *_: []
        out = self.call("gittan_reported_proposals", period=WEEK)
        self.assertEqual((out["chats_without_project"], out["next_action"]), (0, "gittan_reported_confirm"))

    def test_unapproved_hours_never_reach_the_basis(self):
        out = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")
        self.assertEqual((out["rows"], out["next_action"]), ([], "gittan_reported_proposals"))

    def test_approved_in_chat_reaches_the_basis_with_the_persons_words(self):
        handle = self.call("gittan_reported_proposals", period=WEEK, name="client-a")["waiting"][0]["tool_handle"]
        self.confirm((handle, "approve", None), quote="yes, 3.5 h is right")
        [record] = load_records(data_dir=self.home)
        self.assertEqual((record.state, record.hours, record.via, record.answer_quote), ("confirmed", 3.5, "mcp", "yes, 3.5 h is right"))
        self.assertEqual(record.origin_ref, [f"{MON}T0900", f"{MON}T1300"])
        out = self.call("gittan_invoice_basis", customer="Client A Ltd", period="2026-11")
        self.assertEqual(out["rows"], [{"date": MON, "project": "alpha-web", "description": "alpha-web", "hours": 3.5}])
        self.assertNotIn("price", json.dumps(out["rows"]))
        self.assertIsNone(out["next_action"])
        self.assertNotIn("warnings", out)

    def test_hours_already_invoiced_are_not_offered_again(self):
        self.confirm((f"alpha-web@{MON}=3.50", "approve", None))
        row = InvoicedRow("alpha-web", MON, 3.0)
        record_invoiced(Invoiced("file", "client-a", "Client A Ltd", MON, MON, (row,)), self.home)
        out = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")
        self.assertEqual((out["total_hours"], out["already_invoiced_hours"]), (0.5, 3.0))
        record_invoiced(Invoiced("nocfo", "client-a", "Client A Ltd", MON, MON, (InvoicedRow("alpha-web", MON, 0.5),), ref="900"), self.home)
        out = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")
        self.assertEqual((out["rows"], out["next_action"]), ([], None))

    def test_other_hours_and_a_changed_mind(self):
        handle = f"alpha-web@{MON}=3.50"
        self.confirm((handle, "approve", 3))
        self.assertEqual(self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["total_hours"], 3.0)
        decided = self.call("gittan_reported_proposals", period=WEEK, include_decided=True)["decided"]
        self.assertEqual((decided[0]["state"], decided[0]["approved_hours"], decided[0]["tool_handle"]), ("approved", 3.0, handle))
        self.confirm((handle, "leave_out", None), quote="no, skip it")
        self.assertEqual(self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["rows"], [])

    def test_a_day_left_out_stops_asking_until_there_is_more_work(self):
        handle = f"beta-one@{TUE}=1.00"
        self.confirm((handle, "leave_out", None))
        projects = [w["project"] for w in self.call("gittan_reported_proposals", period=WEEK)["waiting"]]
        self.assertEqual(projects, ["alpha-web"])
        self.days[TUE].append(_session(TUE, "20:00", 1.0, {"beta-one": 1.0}))
        bridge_report_cache.clear(None)
        projects = [w["project"] for w in self.call("gittan_reported_proposals", period=WEEK)["waiting"]]
        self.assertEqual(projects, ["alpha-web", "beta-one"])

    def test_one_block_approved_elsewhere_leaves_the_day_partly_open(self):
        append_record(ReportedTimeRecord(MON, "alpha-web", 2.0, "session", "confirmed", [f"{MON}T0900"]), data_dir=self.home)
        [row] = self.call("gittan_reported_proposals", period=WEEK, name="alpha-web")["waiting"]
        self.assertEqual((row["state"], row["approved_hours"]), ("partly_approved", 2.0))
        self.confirm((row["tool_handle"], "approve", None))
        self.assertEqual(self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["total_hours"], 3.5)

    def test_leaving_out_a_partly_approved_day_covers_the_whole_day(self):
        append_record(ReportedTimeRecord(MON, "alpha-web", 2.0, "session", "confirmed", [f"{MON}T0900"]), data_dir=self.home)
        self.confirm((f"alpha-web@{MON}=3.50", "leave_out", None))
        out = self.call("gittan_reported_proposals", period=WEEK, name="alpha-web", include_decided=True)
        self.assertEqual((out["waiting"], out["decided"][0]["state"]), ([], "left_out"))
        self.assertEqual(self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["rows"], [])

    def test_work_that_came_in_after_the_list_was_shown_stops_the_approval(self):
        handle = self.call("gittan_reported_proposals", period=MON, name="alpha-web")["waiting"][0]["tool_handle"]
        self.days[MON][1]["hours_estimated"] = 2.5
        out = self.call("gittan_reported_confirm", fails=True, answer_quote="yes", targets=[{"tool_handle": handle, "action": "approve"}])
        self.assertIn("4.5 h now, not 3.5 h", out["problems"][0]["reason"])

    def test_today_can_be_approved_while_it_goes_on_and_the_rest_is_asked_about_later(self):
        now = date.today().isoformat()
        self.days = {now: [_session(now, "00:00", 1.0, {"beta-one": 1.0})]}
        handle = self.call("gittan_reported_proposals", period="today")["waiting"][0]["tool_handle"]
        self.days[now][0]["hours_estimated"] = 1.5
        self.assertEqual(self.confirm((handle, "approve", None))["approved_hours"], 1.0)
        [row] = self.call("gittan_reported_proposals", period="today")["waiting"]
        self.assertEqual((row["state"], row["approved_hours"], row["observed_hours"]), ("partly_approved", 1.0, 1.5))

    def test_two_chats_answering_at_once_leave_one_approval(self):
        now = date.today().isoformat()
        both_read = threading.Barrier(2, timeout=10)
        sizes = iter((1, 2))

        def blocks(_tools, *_args, **_kwargs):
            # The second chat reads later, when the day has one more block.
            found = [Block(now, "beta-one", 1.0, f"{now}T0{n}00") for n in range(next(sizes))]
            both_read.wait()
            return found

        def slow_plan(items, latest):
            time.sleep(0.05)
            return plan_reported(items, latest)

        target = {"tool_handle": f"beta-one@{now}=1.00", "action": "approve"}
        with patch("core.mcp_tools.GittanTools._blocks", blocks), patch("core.mcp_tools.plan_reported", slow_plan):
            with ThreadPoolExecutor(2) as pool:
                answers = [pool.submit(self.call, "gittan_reported_confirm", targets=[target], answer_quote="yes") for _ in range(2)]
                for answer in answers:
                    answer.result()
        self.assertEqual(reported_hours_by_project_day(data_dir=self.home), {("beta-one", now): 1.0})

    def test_one_bad_target_rejects_the_whole_call(self):
        out = self.call(
            "gittan_reported_confirm", fails=True, answer_quote="yes",
            targets=[{"tool_handle": f"alpha-web@{MON}=3.50", "action": "approve"}, {"tool_handle": f"alpha-web@{TUE}=1.00", "action": "approve"}],
        )
        self.assertEqual(len(out["problems"]), 1)
        self.assertIn(f"no observed time for alpha-web on {TUE}", out["problems"][0]["reason"])
        self.assertEqual(load_records(data_dir=self.home), [])

    def test_hours_that_changed_since_they_were_shown_are_not_approved(self):
        out = self.call("gittan_reported_confirm", fails=True, answer_quote="yes", targets=[{"tool_handle": f"alpha-web@{MON}=2.00", "action": "approve"}])
        self.assertIn("3.5 h now, not 2.0 h", out["problems"][0]["reason"])

    def test_without_the_persons_words_nothing_is_written(self):
        for quote in ("", "  \n"):
            out = self.call("gittan_reported_confirm", fails=True, answer_quote=quote, targets=[{"tool_handle": f"alpha-web@{MON}=3.50", "action": "approve"}])
            self.assertIn("own words", out["error"])
        self.call("gittan_bind_session", fails=True, sessions=["this_chat"], project="alpha-web", answer_quote="")
        self.assertEqual((load_records(data_dir=self.home), read_intents(path=self.home / "intent-capture.jsonl")), ([], []))

    def test_malformed_targets_are_refused(self):
        for target in ("x", {"tool_handle": "alpha-web", "action": "approve"}, {"tool_handle": f"alpha-web@{MON}=3.50", "action": "yes"},
                       {"tool_handle": f"alpha-web@{MON}=3.50", "action": "approve", "hours": 0}, None):
            with self.subTest(target=target):
                self.call("gittan_reported_confirm", fails=True, answer_quote="yes", targets=[target])
        twice = {"tool_handle": f"alpha-web@{MON}=3.50", "action": "approve"}
        self.call("gittan_reported_confirm", fails=True, answer_quote="yes", targets=[twice, twice])

    # --- invoice basis ---

    def test_manual_time_carries_its_note(self):
        append_record(ReportedTimeRecord(TUE, "alpha-web", 1.0, "manual", "confirmed", note="Meeting on site"), data_dir=self.home)
        [row] = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["rows"]
        self.assertEqual(row["description"], "alpha-web, Meeting on site")

    # --- time Gittan did not see ---

    def add(self, *entries, quote="an hour with them on Tuesday", **kwargs):
        keys = ("day", "project", "hours", "description", "change_saved")
        return self.call("gittan_add_time", entries=[dict(zip(keys, e)) for e in entries], answer_quote=quote, **kwargs)

    def test_added_time_reaches_the_invoice_basis_and_the_lists(self):
        out = self.add((TUE, "alpha-web", 1, "Meeting  on\nsite"), (MON, "ALPHA-WEB", 0.5, "Phone call"))
        self.assertEqual([(r["project"], r["state"]) for r in out["saved"]], [("alpha-web", "added")] * 2)
        self.assertEqual({(r.via, r.answer_quote, r.source) for r in load_records(data_dir=self.home)}, {("mcp", "an hour with them on Tuesday", "manual")})
        self.confirm((f"alpha-web@{MON}=3.50", "approve", None))
        rows = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["rows"]
        self.assertEqual([(r["hours"], r["description"]) for r in rows], [(4.0, "alpha-web, Phone call"), (1.0, "alpha-web, Meeting on site")])
        for tool in ("gittan_report", "gittan_reported_proposals"):
            out = self.call(tool, period=WEEK, name="alpha-web")
            self.assertEqual((out["added_hours"], len(out["added_by_person"])), (1.5, 2))
            self.assertNotIn("added_hours", self.call(tool, period=WEEK, name="beta-one"))
        self.assertEqual(self.call("gittan_report", period=WEEK)["observed_hours"], 5.0)

    def test_added_time_keeps_its_description_beside_a_written_invoice_text(self):
        self.confirm((f"alpha-web@{MON}=3.50", "approve", None))
        self.add((MON, "alpha-web", 1, "Meeting"))
        with patch("core.block_edits.invoice_texts", lambda *_a, **_k: {("alpha-web", MON): "alpha-web: Search page"}):
            [row] = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["rows"]
        self.assertEqual(row["description"], "alpha-web: Search page, Meeting")

    def test_the_same_work_is_not_added_twice_but_can_be_changed_and_removed(self):
        def basis():
            return self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["total_hours"]

        self.add((TUE, "alpha-web", 1, "Meeting"))
        again = self.add((TUE, "alpha-web", 1, "meeting"), fails=True)
        self.assertIn("saved already, with 1.0 h", again["problems"][0]["reason"])
        self.assertEqual(self.add((TUE, "alpha-web", 2.5, "meeting", True))["saved"][0]["state"], "changed")
        self.assertEqual(basis(), 2.5)
        self.assertEqual(self.add((TUE, "alpha-web", 0, "Meeting", True))["saved"][0]["state"], "removed")
        self.assertEqual(basis(), 0)
        self.assertIn("nothing to change", self.add((TUE, "alpha-web", 1, "Meeting", True), fails=True)["problems"][0]["reason"])
        self.add((TUE, "alpha-web", 1.5, "Meeting"))
        self.assertEqual(basis(), 1.5)

    def test_time_added_in_the_terminal_is_recognised_despite_its_spaces(self):
        append_record(ReportedTimeRecord(TUE, "alpha-web", 1.0, "manual", "confirmed", note="Meeting  on site"), data_dir=self.home)
        self.assertIn("saved already", self.add((TUE, "alpha-web", 1, "Meeting on site"), fails=True)["problems"][0]["reason"])
        self.add((TUE, "alpha-web", 2, "Meeting on site", True))
        self.assertEqual(reported_hours_by_project_day(data_dir=self.home), {("alpha-web", TUE): 2.0})

    def test_time_added_for_a_project_outside_the_config_is_found_and_can_be_changed(self):
        append_record(ReportedTimeRecord(TUE, "old-site", 1.0, "manual", "confirmed", note="Meeting"), data_dir=self.home)
        for tool in ("gittan_report", "gittan_reported_proposals"):
            self.assertEqual(self.call(tool, period=WEEK, name="old-site")["added_hours"], 1.0)
        self.add((TUE, "old-site", 1, "Another call"), fails=True)
        self.add((TUE, "old-site", 0, "Meeting", True))
        self.assertEqual(reported_hours_by_project_day(data_dir=self.home), {})

    def test_a_period_with_only_added_time_leads_on_to_the_invoice_basis(self):
        self.add(("2026-11-10", "alpha-web", 1, "Meeting"))
        for tool in ("gittan_report", "gittan_reported_proposals"):
            with patch("core.mcp_tools.GittanTools._unsorted_chats", lambda *_: {"sessions": []}):
                self.assertEqual(self.call(tool, period="2026-11-10")["next_action"], "gittan_invoice_basis")

    def test_one_wrong_entry_saves_nothing(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        good = (MON, "alpha-web", 1, "Meeting")
        for bad, reason in (
            ((MON, "client a ltd", 1, "Call"), "more than one project"),
            ((MON, "beta", 1, "Call"), "more than one project"),
            ((MON, "nobody", 1, "Call"), "no project or customer"),
            ((WEEK, "alpha-web", 1, "Call"), "one day"),
            ((f"{date.today()}..{tomorrow}", "alpha-web", 1, "Call"), "one day"),
            ((MON[:7], "alpha-web", 1, "Call"), "one day"),
            ((tomorrow, "alpha-web", 1, "Call"), "not started"),
            ((MON, "alpha-web", 0, "Call"), "above 0"),
            ((MON, "alpha-web", 25, "Call"), "at most 24"),
            ((MON, "alpha-web", 1, "  "), "description"),
            ((MON, "alpha-web", 23.5, "Call"), "would be 24.5 h"),
        ):
            with self.subTest(bad=bad):
                out = self.add(good, bad, fails=True)
                if bad[1] == "client a ltd":
                    self.assertEqual(out["problems"][0]["candidates"], ["alpha-support", "alpha-web"])
                else:
                    self.assertIn(reason, out["problems"][0]["reason"])
        self.add(good, good, fails=True)
        self.add(good, quote=" ", fails=True)
        self.assertEqual(load_records(data_dir=self.home), [])

    def test_hours_that_may_be_billed_already_come_with_a_warning(self):
        append_record(ReportedTimeRecord("2026-10-05", "alpha-web", 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        append_record(ReportedTimeRecord(MON, "alpha-web", 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        record_op(NocfoOpRow("gittan:7:2026-11-01:2026-11-30", "biz", "99", 7, "created", 1.0, "h"), data_dir=self.home)
        october = self.call("gittan_invoice_basis", customer="client-a", period="2026-10")["warnings"]
        self.assertEqual(october, ["2026-10 is marked as invoiced for Client A Ltd"])
        november = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")["warnings"]
        self.assertIn("already made a NoCFO draft for 2026-11-01 to 2026-11-30", november[0])

    def test_titles_of_ordinary_cursor_chats_are_included(self):
        self.days[TUE] = [_session(TUE, "10:00", 1.0, {"beta-one": 1.0}, "Cart total", source="Cursor")]
        out = self.call("gittan_report", period=TUE, include_titles=True)
        self.assertEqual(out["projects"][0]["days"][0]["titles"], ["Cart total"])

    def test_any_key_or_the_name_of_a_customer_gives_all_its_hours(self):
        (self.home / "invoice" / "customers" / "client-a.yaml").write_text(
            CUSTOMER.replace("  - client-a\n", "  - client-a\n  - client-b\n  - client-old\n"), encoding="utf-8")
        for project in ("alpha-web", "beta-one"):
            append_record(ReportedTimeRecord(MON, project, 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        for name in ("client-a", "CLIENT-B", "client-old", "Client A Ltd"):
            with self.subTest(name=name):
                out = self.call("gittan_invoice_basis", customer=name, period="2026-11")
                self.assertEqual((out["customer"], out["total_hours"]), ("Client A Ltd", 2.0))

    def test_two_customers_with_the_same_name_are_never_mixed(self):
        (self.home / "invoice" / "customers" / "other.yaml").write_text(
            "display_name: Client A Ltd\ngittan_customer_keys:\n  - client-b\n", encoding="utf-8")
        for project in ("alpha-web", "beta-one"):
            append_record(ReportedTimeRecord(MON, project, 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        out = self.call("gittan_invoice_basis", customer="client-a", period="2026-11")
        self.assertEqual([r["project"] for r in out["rows"]], ["alpha-web"])
        out = self.call("gittan_invoice_basis", fails=True, customer="Client A Ltd", period="2026-11")
        self.assertEqual(out["candidates"], ["client-a", "client-b"])

    def _writing(self, **files):
        for name, text in files.items():
            (self.home / "invoice" / "customers" / f"client-a.{name}.md").write_text(text, encoding="utf-8")
        append_record(ReportedTimeRecord(MON, "alpha-web", 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        return self.call("gittan_invoice_basis", customer="client-a", period="2026-11", include_writing=True)["writing"]

    def test_the_customers_rules_come_only_when_asked_for(self):
        writing = self._writing(report="To: Kim\nRound to quarter hours", style="Say integration, not deploy")
        self.assertEqual(writing["report_rules"], "To: Kim\nRound to quarter hours")
        self.assertEqual(writing["line_style"], "Say integration, not deploy")
        self.assertTrue(writing["rules_file"].endswith("client-a.report.md"))
        self.assertNotIn("writing", self.call("gittan_invoice_basis", customer="client-a", period="2026-11"))

    def test_the_rules_keep_hours_and_lose_prices(self):
        rules = self._writing(report="Fixed fee €300 a month covers 3 h of upkeep.\nThe rest is 95 EUR/h, once 1 200,50 kr.")["report_rules"]
        self.assertEqual(rules, "Fixed fee … a month covers 3 h of upkeep.\nThe rest is …/h, once ….")

    def test_removing_prices_leaves_the_hours_around_them(self):
        for text, want in {
            "Currency: EUR\n3 h of upkeep are free": "Currency: EUR\n3 h of upkeep are free",
            "Round up to 15\n95 EUR/h": "Round up to 15\n…/h",
            "300:- or 5k€ or 500kr or EUR95 or 5 tkr": "… or … or … or … or …",
            "Monthly fee EUR 300, 3 h included": "Monthly fee …, 3 h included",
            "3 h, 300 EUR and 95 € 3 h": "3 h, … and … 3 h",
            "CHF 1'200.50, 1.200,50 kr, 12 000 PLN, ¥900, 300.-": "…, …, …, …, …",
            "CAD 3D modelling, CAD 300, CAD 3": "CAD 3D modelling, …, …",
            "API 2.0.2, Ron 3 h, try 4 h": "API 2.0.2, Ron 3 h, try 4 h",
            "Krister gets 3 h, room 12": "Krister gets 3 h, room 12",
        }.items():
            with self.subTest(text=text):
                self.assertEqual(without_prices(text), want)

    def test_the_place_of_the_rules_does_not_show_the_user_name(self):
        with patch.object(Path, "home", return_value=self.home):
            self.assertEqual(self._writing()["rules_file"], "~/invoice/customers/client-a.report.md")
        self.assertEqual(self._writing()["rules_file"], str(self.home / "invoice" / "customers" / "client-a.report.md"))

    def test_earlier_lines_are_this_customers_own_and_have_no_amounts(self):
        def accepted(day, project, customer, text):
            ref = f"{day}T0900"
            append_record(ReportedTimeRecord(day, project, 1.0, "session", "confirmed", origin_ref=[ref]), data_dir=self.home)
            append_block_edits([BlockEdit(ref=ref, text=text, customer=customer)], data_dir=self.home)

        accepted("2026-10-05", "alpha-web", "client-a", "Search page, first version")
        accepted("2026-10-06", "alpha-web", "client-a", "Workshop 500 €")
        accepted("2026-10-07", "beta-one", "client-b", "Secret work for B")
        self.assertEqual(self._writing()["earlier_lines"], ["Search page, first version"])

    def test_rules_that_are_cut_or_unreadable_say_so(self):
        self.assertIn("missing", self._writing(report="x" * 12001)["problem"])
        (self.home / "invoice" / "customers" / "client-a.report.md").write_bytes(b"\xff\xfe\xff")
        out = self.call("gittan_invoice_basis", customer="client-a", period="2026-11", include_writing=True)
        self.assertIn("could not be read", out["writing"]["problem"])
        self.assertNotIn("report_rules", out["writing"])

    def test_no_rules_when_the_projects_have_different_customers(self):
        from core.customer_writing import writing_for

        self._writing(report="To: Kim")
        self.assertEqual(writing_for(["client-a", "client-b"], self.home), {})

    def test_a_draft_that_was_turned_down_gives_no_warning(self):
        append_record(ReportedTimeRecord(MON, "alpha-web", 1.0, "manual", "confirmed", note="n"), data_dir=self.home)
        ask = {"customer": "client-a", "period": "2026-11"}

        def op(status, key):
            record_op(NocfoOpRow("gittan:7:2026-11-01:2026-11-30", "biz", "", 7, status, 1.0, "h", key), data_dir=self.home)

        op("pending", "k1")
        self.assertIn("may have made", self.call("gittan_invoice_basis", **ask)["warnings"][0])
        op("rejected", "k1")
        self.assertNotIn("warnings", self.call("gittan_invoice_basis", **ask))
        op("created", "k2")
        op("pending", "k3")
        op("rejected", "k3")
        self.assertIn("already made", self.call("gittan_invoice_basis", **ask)["warnings"][0])

    # --- chats ---

    def test_a_chat_is_bound_with_the_persons_answer_once_it_was_listed(self):
        args = {"sessions": ["chat-1"], "project": "Beta-One", "answer_quote": "that was beta"}
        self.call("gittan_bind_session", fails=True, **args)
        listed = self.call("gittan_pending_sessions")["sessions"]
        self.assertEqual([(s["tool_handle"], s["title"]) for s in listed], [("chat-1", "A quote")])
        self.call("gittan_bind_session", **args)
        [record] = read_intents(path=self.home / "intent-capture.jsonl")
        self.assertEqual((record["project"], record["via"], record["answer_quote"]), ("beta-one", "mcp", "that was beta"))

    def test_this_chat_works_only_where_the_app_says_which_chat_it_is(self):
        args = {"sessions": ["this_chat"], "project": "beta-one", "answer_quote": "beta"}
        self.assertIn("does not tell", self.call("gittan_bind_session", fails=True, **args)["error"])
        self.config.session_id = "ABC-1"
        self.call("gittan_bind_session", **args)
        self.assertEqual(read_intents(path=self.home / "intent-capture.jsonl")[0]["key"], "abc-1")

    def test_an_unknown_project_is_refused_with_the_known_ones(self):
        self.config.session_id = "abc"
        out = self.call("gittan_bind_session", fails=True, sessions=["this_chat"], project="gamma", answer_quote="gamma")
        self.assertIn("beta-one", out["known_projects"])

    def test_every_answer_says_what_comes_next(self):
        for name, args in (("gittan_list_projects", {}), ("gittan_report", {"period": WEEK}), ("gittan_reported_proposals", {"period": WEEK}),
                           ("gittan_pending_sessions", {}), ("gittan_invoice_basis", {"customer": "client-a", "period": WEEK})):
            out = self.call(name, **args)
            self.assertTrue(out["next_action_hint"], name)
            self.assertIn(out["next_action"], [None, *self.server.tools], name)


class PeriodTests(unittest.TestCase):
    def test_periods(self):
        now = date(2026, 12, 23)  # a Wednesday
        for text, expected in {
            "today": ("2026-12-23", "2026-12-23"), "Yesterday": ("2026-12-22", "2026-12-22"),
            "this week": ("2026-12-21", "2026-12-23"), "last  week": ("2026-12-14", "2026-12-20"),
            "last month": ("2026-11-01", "2026-11-30"), "2026-02": ("2026-02-01", "2026-02-28"),
            "2026-12": ("2026-12-01", "2026-12-23"), "2026-11-20": ("2026-11-20", "2026-11-20"),
            "2026-11-01..2026-11-15": ("2026-11-01", "2026-11-15"),
        }.items():
            self.assertEqual(parse_period(text, now=now), expected, text)
        self.assertEqual(parse_period("last month", now=date(2027, 1, 31)), ("2026-12-01", "2026-12-31"))

    def test_bad_periods_explain_themselves(self):
        for text in ("recently", "2026-13", "2026-02-30", None, "2026-11-15..2026-11-01", "2027-01", "2026-01-01..2026-12-01"):
            with self.subTest(text=text), self.assertRaises(ToolError):
                parse_period(text, now=date(2026, 12, 23))


if __name__ == "__main__":
    unittest.main()
