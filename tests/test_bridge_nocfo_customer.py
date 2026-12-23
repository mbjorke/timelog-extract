"""One customer's NoCFO draft, and picking contacts and products by name.

Synthetic data only; every NoCFO network call is mocked.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import bridge_nocfo, bridge_nocfo_options, nocfo_client
from core.bridge_nocfo import parse_nocfo_request, run_nocfo_invoice
from core.bridge_reported import BadRequest
from core.nocfo_client import NocfoCredentials, NocfoHttpError
from core.reported_time import ReportedTimeRecord, append_record

FULL = {"type": "BUSINESS", "invoicing_street": "S 1", "invoicing_city": "C", "invoicing_postal_code": "1", "contact_business_id": "9"}
CONTACTS = {
    101: {"id": 101, "name": "Kettu Oy", **FULL},
    202: {"id": 202, "name": "Saimaa Oy", "type": "BUSINESS"},  # no address: NoCFO would refuse it
}
PRODUCT = {"name": "Hour", "unit": "h", "vat_exclusive_amount": 95.0, "vat_rate": 25.5, "vat_code": 1}
WEEK = {"from": "2026-11-23", "to": "2026-11-29"}


class NocfoCustomerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = {"GITTAN_HOME": str(self.dir), "NOCFO_API_TOKEN": "synthetic", "NOCFO_BUSINESS": "biz"}
        for patcher in (
            patch.dict(os.environ, env),
            patch.object(nocfo_client, "nocfo_cli_config_path", return_value=self.dir / "none.json"),
            patch.object(bridge_nocfo, "get_contact", side_effect=lambda _c, cid: CONTACTS[cid]),
            patch.object(bridge_nocfo, "get_product", side_effect=lambda _c, pid: {"id": pid, **PRODUCT}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = self.dir / "timelog_projects.json"
        rows = [("kettu-portal", 101), ("kettu-app", 101), ("saimaa-site", 202)]
        self.config.write_text(json.dumps({"projects": [
            {"name": name, "match_terms": [name], "nocfo_contact_id": contact, "nocfo_product_id": 7} for name, contact in rows
        ]}), encoding="utf-8")
        for project in ("kettu-portal", "kettu-app", "saimaa-site", "blog"):
            append_record(ReportedTimeRecord(date="2026-11-24", project=project, hours=2.0, source="manual", state="confirmed", note="synthetic"), data_dir=self.dir)

    def run_bridge(self, **body):
        return run_nocfo_invoice(parse_nocfo_request({**WEEK, **body}), self.config, self.dir)

    def test_another_customers_missing_address_does_not_block_this_one(self):
        self.assertFalse(self.run_bridge(dryRun=True, checkReceiver=True)["ok"])
        answer = self.run_bridge(dryRun=True, checkReceiver=True, projects=["kettu-portal", "kettu-app"])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([d["contactName"] for d in answer["data"]["drafts"]], ["Kettu Oy"])
        self.assertEqual(answer["data"]["unmapped"], {})

    def test_create_makes_only_the_asked_customers_draft(self):
        with patch.object(bridge_nocfo, "create_draft_invoice", return_value={"id": 900, "status": "DRAFT"}) as create:
            answer = self.run_bridge(dryRun=False, attachTimesheet=False, projects=["kettu-portal", "kettu-app"])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(create.call_count, 1)
        self.assertEqual(create.call_args[0][1]["receiver"], 101)

    def test_a_draft_is_never_split_between_a_contacts_projects(self):
        answer = self.run_bridge(dryRun=True, projects=["kettu-portal"])
        self.assertEqual([r["project"] for r in answer["data"]["drafts"][0]["rows"]], ["kettu-app", "kettu-portal"])

    def test_projects_must_be_names(self):
        for bad in ([], "kettu-portal", [1], [""]):
            with self.assertRaises(BadRequest):
                parse_nocfo_request({**WEEK, "projects": bad})

    def test_project_and_projects_together_are_refused(self):
        # Together they would leave a contact's hours off a draft that claims the whole period.
        with self.assertRaises(BadRequest):
            parse_nocfo_request({**WEEK, "project": "kettu-portal", "projects": ["kettu-portal", "kettu-app"]})


class NocfoOptionsTests(unittest.TestCase):
    def setUp(self):
        self.creds = NocfoCredentials("synthetic", "biz")
        status = type("Status", (), {"credentials": self.creds})()
        patcher = patch.object(bridge_nocfo_options, "inspect_nocfo_credentials", return_value=status)
        self.inspect = patcher.start()
        self.addCleanup(patcher.stop)

    def test_lists_names_across_pages_without_addresses(self):
        def answer(_creds, method, path, **_kw):
            self.assertEqual(method, "GET")
            if "/product/" in path:
                return {"results": [{"id": 7, **PRODUCT}], "next": None}
            if "page=1&" in path:
                return {"results": [CONTACTS[202]], "next": "https://api/next"}
            return {"results": [CONTACTS[101], {"name": "no id"}], "next": None}

        with patch.object(nocfo_client, "_request", side_effect=answer):
            result = bridge_nocfo_options.nocfo_options(None)
        self.assertTrue(result["ok"])
        self.assertEqual([c["name"] for c in result["data"]["contacts"]], ["Kettu Oy", "Saimaa Oy"])
        self.assertIn("invoicing_street", result["data"]["contacts"][1]["missingFields"])
        self.assertEqual(result["data"]["products"], [{"id": 7, "name": "Hour", "unit": "h", "price": 95.0}])
        self.assertNotIn("S 1", json.dumps(result))
        self.assertFalse(result["data"]["truncated"])

    def test_a_slow_nocfo_does_not_hold_the_picker_page_after_page(self):
        clock = iter(range(0, 1000, 8))  # every look at the clock is 8 s later
        with patch.object(nocfo_client, "_request", return_value={"results": [], "next": "more"}) as request:
            with patch("time.monotonic", side_effect=lambda: next(clock)), patch.object(bridge_nocfo_options, "monotonic", side_effect=lambda: next(clock)):
                answer = bridge_nocfo_options.nocfo_options(None)
        self.assertEqual(answer["data"], {"code": "nocfo_read_error"})
        self.assertLess(request.call_count, 4)

    def test_says_why_it_could_not_list(self):
        with patch.object(nocfo_client, "_request", side_effect=NocfoHttpError("no", 401)):
            self.assertEqual(bridge_nocfo_options.nocfo_options(None)["data"], {"code": "nocfo_read_error", "httpStatus": 401})
        with patch.object(nocfo_client, "_request", side_effect=RuntimeError("down")):
            self.assertEqual(bridge_nocfo_options.nocfo_options(None)["data"], {"code": "nocfo_read_error"})
        self.inspect.return_value.credentials = None
        self.assertEqual(bridge_nocfo_options.nocfo_options(None)["data"]["code"], "missing_credentials")


if __name__ == "__main__":
    unittest.main()
