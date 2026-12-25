"""What has been invoiced is remembered, so no hour reaches two invoices.

Synthetic data only; every NoCFO network call is mocked.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core import bridge_nocfo, invoiced_time as it, nocfo_invoice as ni, reported_time as rt
from core.bridge_invoiced import handle_invoiced
from core.customer_files import billing_layer
from core.local_bridge import BridgeConfig, handle

MON, TUE, LATER = "2026-11-23", "2026-11-24", "2026-11-04"
PROJECTS = {
    "projects": [
        {
            "name": "kettu-portal",
            "customer": "Kettu",
            "match_terms": ["kettu"],
            "nocfo_contact_id": 101,
            "nocfo_product_id": 7,
        },
        {"name": "saimaa-site", "customer": "Saimaa", "match_terms": ["saimaa"]},
    ]
}
PRODUCT = {
    "id": 7,
    "name": "Consulting",
    "unit": "h",
    "vat_exclusive_amount": 95.0,
    "vat_rate": 25.5,
    "vat_code": 1,
}
CONTACT = {
    "id": 101,
    "type": "BUSINESS",
    "name": "Kettu Oy",
    "invoicing_street": "Harbor 1",
    "invoicing_city": "Test City",
    "invoicing_postal_code": "00100",
    "contact_business_id": "1234567-8",
}


class InvoicedTimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config_file = self.home / "timelog_projects.json"
        self.config_file.write_text(json.dumps(PROJECTS), encoding="utf-8")
        customers = self.home / "invoice" / "customers"
        customers.mkdir(parents=True)
        for slug, key, rate in (("kettu", "Kettu", 95), ("saimaa", "Saimaa", 80)):
            (customers / f"{slug}.yaml").write_text(
                f"slug: {slug}\ndisplay_name: {key} Oy\ngittan_customer_keys:\n  - {key}\nhourly_rate_eur: {rate}\n",
                encoding="utf-8",
            )
        env = patch.dict(
            os.environ,
            {"GITTAN_HOME": str(self.home), "NOCFO_API_TOKEN": "t", "NOCFO_BUSINESS": "demo-oy"},
        )
        env.start()
        self.addCleanup(env.stop)
        self.lock = threading.Lock()

    def approve(self, day, hours, project="kettu-portal", refs=()):
        rt.append_record(
            rt.ReportedTimeRecord(
                date=day,
                project=project,
                hours=hours,
                source="session" if refs else "manual",
                state="confirmed",
                note="approved",
                origin_ref=list(refs),
            ),
            data_dir=self.home,
        )

    def ask(self, **body):
        return handle_invoiced(
            body,
            billing=lambda: billing_layer(PROJECTS, self.home),
            projects=lambda: PROJECTS["projects"],
            data_dir=self.home,
            lock=self.lock,
        )

    def record(self, *rows, customer="kettu", start="2026-11-01", end="2026-11-30", **more):
        keys = ("project", "day", "hours", "text", "refs")
        return self.ask(
            action="record",
            customer=customer,
            rows=[dict(zip(keys, r)) for r in rows],
            **{"from": start, "to": end},
            **more,
        )

    def nocfo(self, start, end, dry=False, response=None, **more):
        """One bridge call for a period; returns the reply and the bodies sent to NoCFO."""
        req = bridge_nocfo.parse_nocfo_request(
            {"from": start, "to": end, "dryRun": dry, "attachTimesheet": False, **more}
        )
        how = (
            {"side_effect": response}
            if isinstance(response, Exception) or callable(response)
            else {"return_value": response or {"id": 900, "status": "DRAFT"}}
        )
        with (
            patch.object(bridge_nocfo, "get_product", return_value=PRODUCT),
            patch.object(bridge_nocfo, "get_contact", return_value=CONTACT),
            patch.object(bridge_nocfo, "create_draft_invoice", **how) as create,
        ):
            reply = bridge_nocfo.run_nocfo_invoice(
                req, projects_config=self.config_file, data_dir=self.home
            )
        return reply, [c.args[1] for c in create.call_args_list]

    # --- one week, then its whole month ---------------------------------------

    def test_a_week_and_then_its_month_bills_the_week_once(self):
        self.approve(MON, 3.0)
        self.approve(LATER, 2.0)
        _, [week] = self.nocfo("2026-11-23", "2026-11-29")
        self.assertEqual([r["product_count"] for r in week["rows"]], [3.0])
        _, [month] = self.nocfo("2026-11-01", "2026-11-30", response={"id": 901})
        self.assertEqual([r["product_count"] for r in month["rows"]], [2.0])
        reply, sent = self.nocfo("2026-11-01", "2026-11-30")
        self.assertEqual((reply["data"]["code"], sent), ("already_invoiced", []))
        self.assertEqual(
            [(r.ref, r.customer, r.total) for r in it.load_invoiced(self.home)],
            [("900", "kettu", 285.0), ("901", "kettu", 190.0)],
        )

    def test_work_approved_later_the_same_day_is_still_invoiced(self):
        self.approve(MON, 3.0)
        self.nocfo("2026-11-23", "2026-11-29")
        self.approve(MON, 4.5)
        _, [body] = self.nocfo("2026-11-23", "2026-11-29", response={"id": 901})
        self.assertEqual([r["product_count"] for r in body["rows"]], [1.5])

    def test_an_attempt_nocfo_never_answered_stops_the_month_too(self):
        self.approve(MON, 3.0)
        self.nocfo("2026-11-23", "2026-11-29", response=TimeoutError("no answer"))
        reply, sent = self.nocfo("2026-11-01", "2026-11-30")
        self.assertEqual((reply["data"]["drafts"][0]["status"], sent), ("skipped", []))

    def test_a_draft_from_before_rows_were_kept_stops_an_overlapping_period(self):
        self.approve(MON, 3.0)
        ni.record_op(
            ni.NocfoOpRow(
                marker="gittan:101:2026-11-23:2026-11-29",
                business="demo-oy",
                invoice_id="800",
                contact_id=101,
                status="created",
                total_hours=3.0,
                payload_hash="x",
            ),
            data_dir=self.home,
        )
        reply, sent = self.nocfo("2026-11-01", "2026-11-30")
        self.assertEqual((reply["data"]["drafts"][0]["reason"], sent), ("already_created", []))
        self.approve("2026-12-01", 1.0)
        self.assertEqual(len(self.nocfo("2026-12-01", "2026-12-31")[1]), 1)

    def test_rows_that_cannot_be_kept_leave_the_period_blocked(self):
        self.approve(MON, 3.0)
        with patch.object(bridge_nocfo, "record_invoiced_draft", side_effect=OSError("disk full")):
            reply, _ = self.nocfo("2026-11-23", "2026-11-29")
        self.assertIn("could not remember", reply["output"])
        self.assertEqual(self.nocfo("2026-11-01", "2026-11-30")[1], [])

    def test_hours_invoiced_while_the_draft_is_made_stop_it(self):
        self.approve(MON, 3.0)
        real = bridge_nocfo.blocking_markers

        def meanwhile(*args, **kwargs):
            if not it.load_invoiced(self.home):
                self.record(("kettu-portal", MON, 3.0))
            return real(*args, **kwargs)

        with patch.object(bridge_nocfo, "blocking_markers", side_effect=meanwhile):
            reply, sent = self.nocfo("2026-11-23", "2026-11-29")
        self.assertEqual(sent, [])
        self.assertIn("Nothing was sent", reply["output"])

    def test_a_report_made_during_the_first_draft_stops_the_second(self):
        linked = [
            PROJECTS["projects"][0],
            {**PROJECTS["projects"][1], "nocfo_contact_id": 202, "nocfo_product_id": 7},
        ]
        self.config_file.write_text(json.dumps({"projects": linked}), encoding="utf-8")
        self.approve(MON, 3.0)
        self.approve(MON, 1.0, project="saimaa-site")

        def first(*_args, **_kwargs):
            if not it.load_invoiced(self.home):
                self.record(("saimaa-site", MON, 1.0), customer="saimaa")
            return {"id": 900, "status": "DRAFT"}

        _, sent = self.nocfo("2026-11-23", "2026-11-29", response=first)
        self.assertEqual([body["receiver"] for body in sent], [101])

    def test_force_new_takes_all_the_hours_again(self):
        self.approve(MON, 3.0)
        self.nocfo("2026-11-23", "2026-11-29")
        _, [body] = self.nocfo("2026-11-23", "2026-11-29", response={"id": 901}, forceNew=True)
        self.assertEqual([r["product_count"] for r in body["rows"]], [3.0])

    # --- work reports -----------------------------------------------------------

    def test_a_work_report_keeps_the_hours_off_the_next_draft_until_undone(self):
        self.approve(MON, 3.0, refs=[f"{MON}T0900"])
        status, reply = self.record(("kettu-portal", MON, 3.0, " Search \n page ", [f"{MON}T0900"]))
        self.assertEqual((status, reply["ok"]), (200, True), reply)
        [saved] = reply["data"]["records"]
        self.assertEqual(
            (saved["to"], saved["total"], saved["hours"], saved["customer_name"]),
            ("file", 285.0, 3.0, "Kettu Oy"),
        )
        self.assertEqual(
            saved["rows"][0],
            {
                "project": "kettu-portal",
                "day": MON,
                "hours": 3.0,
                "text": "Search page",
                "rate": 95.0,
                "refs": [f"{MON}T0900"],
            },
        )
        self.assertEqual(self.nocfo("2026-11-01", "2026-11-30")[1], [])
        self.assertEqual(self.ask(action="undo", id=reply["data"]["id"])[1]["data"]["records"], [])
        self.assertEqual(self.ask(action="undo", id=reply["data"]["id"])[0], 400)
        self.assertEqual(len(self.nocfo("2026-11-01", "2026-11-30")[1]), 1)

    def test_a_draft_with_unknown_rows_stops_the_report_until_the_person_has_looked(self):
        self.approve(MON, 3.0)
        self.approve(LATER, 1.0)
        self.nocfo("2026-11-23", "2026-11-29", response=TimeoutError("no answer"))
        row = ("kettu-portal", MON, 3.0)
        reply = self.record(row)[1]
        self.assertEqual(
            (reply["ok"], reply["data"]["code"], reply["data"]["from"]),
            (False, "maybe_invoiced", "2026-11-23"),
        )
        self.assertEqual(it.load_invoiced(self.home), [])
        self.assertTrue(self.record(("kettu-portal", LATER, 1.0))[1]["ok"], "another week is free")
        self.assertTrue(self.record(row, checked=True)[1]["ok"])

    def test_rounding_never_lets_in_a_day_with_nothing_left(self):
        self.approve(MON, 3.0)
        self.assertFalse(self.record(("kettu-portal", TUE, 0.05))[1]["ok"], "never approved")
        self.assertTrue(self.record(("kettu-portal", MON, 3.04))[1]["ok"])
        self.assertFalse(self.record(("kettu-portal", MON, 0.05))[1]["ok"], "invoiced already")

    def test_only_approved_hours_of_the_customer_are_taken(self):
        self.approve(MON, 3.0)
        self.approve(MON, 1.0, project="saimaa-site")
        for rows in ([("kettu-portal", MON, 3.5)], [("kettu-portal", TUE, 1.0)]):
            status, reply = self.record(*rows)
            self.assertEqual((status, reply["ok"]), (200, False))
        self.assertTrue(self.record(("kettu-portal", MON, 3.0))[1]["ok"])
        self.assertFalse(self.record(("kettu-portal", MON, 1.0))[1]["ok"], "the same hours twice")
        for rows, more in (
            ([("saimaa-site", MON, 1.0)], {}),
            ([("kettu-portal", MON, 1.0)], {"customer": "nobody"}),
            ([("kettu-portal", MON, 1.0)], {"end": "2026-11-10"}),
            ([("kettu-portal", MON, -1)], {}),
            ([("kettu-portal", MON, True)], {}),
            ([("kettu-portal", MON, 1.0)] * 2, {}),
            ([], {}),
        ):
            self.assertEqual(self.record(*rows, **more)[0], 400, rows)

    def test_the_pdf_can_be_fetched_again(self):
        self.approve(MON, 3.0)
        made = self.record(("kettu-portal", MON, 3.0, "Sökning <b>& mer 漢"))[1]["data"]["id"]
        for language, name in (("sv", "tidsunderlag"), ("en", "work-report")):
            data = self.ask(action="pdf", id=made, language=language)[1]["data"]
            self.assertEqual(data["filename"], f"{name}-kettu-oy-{MON}.pdf")
            self.assertTrue(base64.b64decode(data["base64"]).startswith(b"%PDF-"))
        self.assertEqual(self.ask(action="pdf", id="x")[0], 400)
        self.assertEqual(self.ask(action="pdf", id=made, language="fi")[0], 400)

    def test_the_route_is_served(self):
        config = BridgeConfig(
            port=0,
            projects_config=self.config_file,
            allowed_origins=frozenset(),
            data_dir=self.home,
        )
        self.assertEqual(
            handle("invoiced", {"action": "show"}, config),
            (200, {"ok": True, "data": {"records": []}, "output": ""}),
        )

    def test_a_renamed_project_does_not_make_its_hours_billable_again(self):
        self.approve(MON, 3.0)
        self.nocfo("2026-11-23", "2026-11-29")
        renamed = {**PROJECTS["projects"][0], "name": "kettu-app", "aliases": ["kettu-portal"]}
        self.config_file.write_text(json.dumps({"projects": [renamed]}), encoding="utf-8")
        reply, sent = self.nocfo("2026-11-01", "2026-11-30")
        self.assertEqual((reply["data"]["code"], sent), ("already_invoiced", []))

    # --- the file ---------------------------------------------------------------

    def test_the_file_is_private_and_a_damaged_line_stops_new_invoices(self):
        self.approve(MON, 3.0)
        self.record(("kettu-portal", MON, 3.0))
        path = it.invoiced_path(self.home)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.write_text(path.read_text(encoding="utf-8") + '{"id": "half', encoding="utf-8")
        reply, sent = self.nocfo("2026-11-01", "2026-11-30")
        self.assertEqual((reply["ok"], sent), (False, []))
        self.assertIn("line 2", reply["output"])
        self.assertFalse(self.ask(action="show")[1]["ok"])

    def test_rounding_is_not_left_over_work(self):
        key = ("a", MON)
        self.assertEqual(it.still_to_invoice({key: 3.0}, {key: 2.99}), {})
        self.assertEqual(it.still_to_invoice({key: 3.0}, {key: 3.2}), {})
        self.assertEqual(it.still_to_invoice({key: 3.0}, {key: 2.5}), {key: 0.5})


if __name__ == "__main__":
    unittest.main()
