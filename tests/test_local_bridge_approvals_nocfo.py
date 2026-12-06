"""Tests for `/__gittan/reported` and `/__gittan/nocfo-invoice` on `gittan serve`.

Synthetic data only; every NoCFO network call is mocked.
"""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core import bridge_nocfo, nocfo_client, nocfo_invoice as ni, reported_time as rt
from core.local_bridge import _REPORT_CACHE, BridgeConfig, make_server

PROJECTS = {
    "projects": [
        {
            "name": "kettu-portal",
            "customer": "Kettu Logistics Oy",
            "match_terms": ["kettu"],
            "nocfo_contact_id": 101,
            "nocfo_product_id": 7,
        },
        {
            "name": "saimaa-site",
            "customer": "Saimaa Studio Oy",
            "match_terms": ["saimaa"],
            "nocfo_contact_id": 202,
            "nocfo_product_id": 8,
        },
        {
            "name": "side-project",
            "match_terms": ["side"],
        },
    ]
}

PRODUCT_7 = {
    "id": 7,
    "name": "Consulting",
    "unit": "h",
    "amount": 119.23,
    "vat_exclusive_amount": 95.0,
    "vat_rate": 25.5,
    "vat_code": 1,
}

CONTACT_OK = {
    "id": 101,
    "type": "BUSINESS",
    "name": "Kettu Logistics Oy",
    "invoicing_street": "Harbor 1",
    "invoicing_city": "Test City",
    "invoicing_postal_code": "00100",
    "contact_business_id": "1234567-8",
}

CONTACT_INCOMPLETE = {
    "id": 101,
    "type": "BUSINESS",
    "name": "Kettu Logistics Oy",
    "invoicing_street": "",
    "invoicing_city": "Test City",
    "invoicing_postal_code": "  ",
    "contact_business_id": "",
}


class BridgeApprovalsAndNocfoTests(unittest.TestCase):
    def setUp(self):
        _REPORT_CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "timelog_projects.json").write_text(json.dumps(PROJECTS), encoding="utf-8")
        self.cli_cfg_path = self.home / ".config" / "nocfo-cli" / "config.json"
        self.cli_cfg_patch = patch.object(nocfo_client, "nocfo_cli_config_path", return_value=self.cli_cfg_path)
        self.cli_cfg_patch.start()
        self.env = patch.dict(
            os.environ,
            {"GITTAN_HOME": str(self.home), "NOCFO_API_TOKEN": "", "NOCFO_BUSINESS": ""},
        )
        self.env.start()
        self.config = BridgeConfig(
            port=0,
            projects_config=self.home / "timelog_projects.json",
            allowed_origins=frozenset({"https://hive.example"}),
            data_dir=self.home,
        )
        self.server = make_server(self.config)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.cli_cfg_patch.stop()
        self.tmp.cleanup()

    def request(self, method, route, body=None, origin=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.config.port, timeout=30)
        headers = {"Host": host or f"127.0.0.1:{self.config.port}"}
        if origin:
            headers["Origin"] = origin
        raw = None
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, f"/__gittan/{route}", body=raw, headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, dict(res.getheaders()), (json.loads(data) if data else None)

    # --- Guards & validation --------------------------------------------------

    def test_guards_apply_to_reported_and_nocfo_routes(self):
        for route in ("reported", "nocfo-invoice"):
            status, _, _ = self.request("POST", route, {}, origin="https://evil.example")
            self.assertEqual(status, 403, route)
            status, _, _ = self.request("POST", route, {}, host=f"evil.example:{self.config.port}")
            self.assertEqual(status, 403, route)
            status, _, _ = self.request("GET", route)
            self.assertEqual(status, 405, route)

    def test_reported_validation_rejects_bad_inputs(self):
        bad_bodies = [
            {"action": "delete"},
            {"action": "show", "from": "2026-11-23"},
            {"action": "show", "from": "2026-11-29", "to": "2026-11-23"},
            {"action": "show", "from": "2026-02-30", "to": "2026-03-01"},
            {"action": "set", "items": []},
            {"action": "set", "items": [{"project": "-flag", "day": "2026-11-23", "hours": 1, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "p", "day": "2026-11-23", "hours": 0, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "p", "day": "2026-11-23", "hours": 25, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "p", "day": "2026-11-23", "hours": True, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "p", "day": "2026-11-23", "hours": 2, "originRef": []}]},
            {"action": "set", "items": [{"project": "p", "day": "2026-11-23", "approved": False, "hours": 2}]},
            {
                "action": "set",
                "items": [
                    {"project": "p", "day": "2026-11-23", "hours": 1, "originRef": ["a"]},
                    {"project": "p", "day": "2026-11-23", "hours": 2, "originRef": ["b"]},
                ],
            },
        ]
        for body in bad_bodies:
            status, _, _ = self.request("POST", "reported", body)
            self.assertEqual(status, 400, body)

    def test_nocfo_validation_rejects_bad_inputs_and_forbidden_keys(self):
        bad_bodies = [
            {},
            {"from": "2026-11-29", "to": "2026-11-23"},
            {"from": "2026-11-23", "to": "2026-02-30"},
            {"from": "2026-11-23", "to": "2026-11-29", "dryRun": "no"},
            {"from": "2026-11-23", "to": "2026-11-29", "paymentDays": -1},
            {"from": "2026-11-23", "to": "2026-11-29", "paymentDays": True},
            {"from": "2026-11-23", "to": "2026-11-29", "token": "secret"},
            {"from": "2026-11-23", "to": "2026-11-29", "nocfoApiToken": "secret"},
            {"from": "2026-11-23", "to": "2026-11-29", "status": "ACCEPTED"},
            {"from": "2026-11-23", "to": "2026-11-29", "send": True},
        ]
        for body in bad_bodies:
            status, _, _ = self.request("POST", "nocfo-invoice", body)
            self.assertEqual(status, 400, body)

    # --- /__gittan/reported round-trips & cache invalidation ------------------

    def test_reported_approve_partial_full_dismiss_and_manual_preservation(self):
        # Pre-existing manual time on the same project+day must never be touched by session toggles.
        rt.append_record(
            rt.ReportedTimeRecord(
                date="2026-11-24",
                project="kettu-portal",
                hours=1.0,
                source="manual",
                state="confirmed",
                note="phone call",
            ),
            data_dir=self.home,
        )

        # 1. Approve 1 of 2 sessions (3.5h out of 4.5h observed) -> edited
        status, _, body = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 3.5,
                        "observedHours": 4.5,
                        "originRef": ["2026-11-24T0900"],
                    }
                ],
            },
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["edited"], 1)
        # 3.5h session + 1.0h manual = 4.5h in the invoice read layer
        self.assertEqual(
            rt.reported_hours_by_project_day(data_dir=self.home),
            {("kettu-portal", "2026-11-24"): 4.5},
        )

        # 2. Approve both sessions (4.5h == 4.5h observed) -> supersedes previous record, no double count
        status, _, body = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 4.5,
                        "observedHours": 4.5,
                        "originRef": ["2026-11-24T0900", "2026-11-24T1300"],
                    }
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["confirmed"], 1)
        self.assertEqual(
            rt.reported_hours_by_project_day(data_dir=self.home),
            {("kettu-portal", "2026-11-24"): 5.5},
        )

        # 3. Repeating the exact same approval is an idempotent no-op
        _, _, repeat = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 4.5,
                        "observedHours": 4.5,
                        "originRef": ["2026-11-24T1300", "2026-11-24T0900"],
                    }
                ],
            },
        )
        self.assertEqual((repeat["data"]["already"], repeat["data"]["written"]), (1, 0))

        # 4. Dismiss session approval -> manual record remains, session hours removed
        _, _, dismissed = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [{"project": "kettu-portal", "day": "2026-11-24", "approved": False}],
            },
        )
        self.assertEqual(dismissed["data"]["dismissed"], 1)
        self.assertEqual(
            rt.reported_hours_by_project_day(data_dir=self.home),
            {("kettu-portal", "2026-11-24"): 1.0},
        )

        # 5. Show reflects the remaining manual record
        _, _, shown = self.request("POST", "reported", {"action": "show", "from": "2026-11-23", "to": "2026-11-29"})
        self.assertEqual(len(shown["data"]["records"]), 1)
        self.assertEqual(shown["data"]["records"][0]["source"], "manual")
        self.assertEqual(shown["data"]["totals"], [{"project": "kettu-portal", "day": "2026-11-24", "hours": 1.0}])

    def test_reported_preserves_per_issue_records_when_total_matches(self):
        for issue, hrs, ref in (("KAN-2", 2.0, "2026-11-24T0900"), ("KAN-3", 2.5, "2026-11-24T1300")):
            rt.append_record(
                rt.ReportedTimeRecord(
                    date="2026-11-24",
                    project="kettu-portal",
                    hours=hrs,
                    source="session",
                    state="confirmed",
                    origin_ref=[ref],
                    issue_key=issue,
                ),
                data_dir=self.home,
            )
        _, _, body = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 4.5,
                        "originRef": ["2026-11-24T0900", "2026-11-24T1300"],
                    }
                ],
            },
        )
        self.assertEqual((body["data"]["already"], body["data"]["written"]), (1, 0))
        issues = {r.issue_key for r in rt.query(data_dir=self.home, states=rt.REPORTED_STATES)}
        self.assertEqual(issues, {"KAN-2", "KAN-3"})

    def test_reported_write_invalidates_report_cache_and_dry_run_does_not(self):
        calls = []
        self.config.runner = lambda args: calls.append(args[0]) or (True, '{"version": "4"}')
        self.request("POST", "report", {"from": "2026-11-23", "to": "2026-11-29"})
        self.assertEqual(calls.count("report"), 1)

        # dryRun does not write or clear cache
        _, _, dry = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "dryRun": True,
                "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": 2.0, "originRef": ["2026-11-24T0900"]}],
            },
        )
        self.assertTrue(dry["ok"])
        self.assertEqual(rt.reported_hours_by_project_day(data_dir=self.home), {})
        self.request("POST", "report", {"from": "2026-11-23", "to": "2026-11-29"})
        self.assertEqual(calls.count("report"), 1)

        # real write invalidates cache
        self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": 2.0, "originRef": ["2026-11-24T0900"]}],
            },
        )
        self.request("POST", "report", {"from": "2026-11-23", "to": "2026-11-29"})
        self.assertEqual(calls.count("report"), 2)

    # --- /__gittan/nocfo-invoice end-to-end -----------------------------------

    def _approve_kettu_and_side(self):
        self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "hours": 3.5,
                        "observedHours": 3.5,
                        "originRef": ["2026-11-24T0900"],
                    },
                    {
                        "project": "side-project",
                        "day": "2026-11-24",
                        "hours": 1.5,
                        "observedHours": 1.5,
                        "originRef": ["2026-11-24T1500"],
                    },
                ],
            },
        )

    def test_nocfo_dry_run_is_offline_by_default_and_reports_unmapped(self):
        self._approve_kettu_and_side()
        with patch.object(bridge_nocfo, "get_product") as gp, \
                patch.object(bridge_nocfo, "get_contact") as gc, \
                patch.object(bridge_nocfo, "create_draft_invoice") as cd:
            status, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29"},
            )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["dryRun"])
        gp.assert_not_called()
        gc.assert_not_called()
        cd.assert_not_called()
        self.assertFalse(body["data"]["nocfoConfigured"])
        self.assertEqual(body["data"]["missingEnv"], ["NOCFO_API_TOKEN", "NOCFO_BUSINESS"])
        self.assertEqual(body["data"]["unmapped"], {"side-project": 1.5})
        self.assertEqual(len(body["data"]["drafts"]), 1)
        self.assertEqual(body["data"]["drafts"][0]["contactId"], 101)
        self.assertEqual(body["data"]["drafts"][0]["totalHours"], 3.5)
        self.assertEqual(body["data"]["drafts"][0]["status"], "preview")
        att = body["data"]["drafts"][0]["attachment"]
        self.assertEqual(att["status"], "planned")
        self.assertEqual(att["format"], "pdf")
        self.assertEqual(att["rowCount"], 1)
        self.assertEqual(att["totalHours"], 3.5)
        self.assertTrue(att["filename"].endswith(".pdf"))

    def test_nocfo_dry_run_with_check_receiver_surfaces_missing_fields(self):
        self._approve_kettu_and_side()
        secret = "super-secret-nocfo-token-xyz"
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": secret, "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_INCOMPLETE), \
                patch.object(bridge_nocfo, "create_draft_invoice") as cd:
            status, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": True, "checkReceiver": True},
            )
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["data"]["code"], "blocked")
        draft = body["data"]["drafts"][0]
        self.assertEqual(draft["status"], "blocked")
        self.assertEqual(draft["reason"], "missing_receiver_fields")
        self.assertEqual(
            draft["missingFields"],
            ["invoicing_street", "invoicing_postal_code", "contact_business_id"],
        )
        cd.assert_not_called()
        self.assertEqual(ni.load_ops(data_dir=self.home), [])
        self.assertNotIn(secret, json.dumps(body))

    def test_nocfo_create_missing_credentials_returns_structured_error(self):
        self._approve_kettu_and_side()
        status, _, body = self.request(
            "POST",
            "nocfo-invoice",
            {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
        )
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["data"]["code"], "missing_credentials")
        self.assertEqual(body["data"]["missingEnv"], ["NOCFO_API_TOKEN", "NOCFO_BUSINESS"])
        self.assertIn("nocfo auth configure", body["output"])

    def test_nocfo_bridge_uses_nocfo_auth_fallback_and_never_leaks_credentials(self):
        self._approve_kettu_and_side()
        stored_tok = "bridge-nocfo-auth-secret-999"
        secret_biz = "bridge-private-biz-oy"
        self.cli_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        self.cli_cfg_path.write_text(json.dumps({"api_token": stored_tok}), encoding="utf-8")
        self.cli_cfg_path.chmod(0o600)

        # 1. Partial: token from nocfo auth, NOCFO_BUSINESS unset -> only NOCFO_BUSINESS missing, no token leak
        status_partial, _, partial = self.request(
            "POST",
            "nocfo-invoice",
            {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
        )
        self.assertEqual(status_partial, 200)
        self.assertFalse(partial["ok"])
        self.assertFalse(partial["data"]["nocfoConfigured"])
        self.assertEqual(partial["data"]["code"], "missing_credentials")
        self.assertEqual(partial["data"]["missingEnv"], ["NOCFO_BUSINESS"])
        self.assertNotIn(stored_tok, json.dumps(partial))

        # 2. Full fallback: token from nocfo auth + NOCFO_BUSINESS in env -> creates draft & attaches PDF
        with patch.dict(os.environ, {"NOCFO_BUSINESS": secret_biz}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", return_value={"id": 940, "status": "DRAFT"}) as cd, \
                patch.object(bridge_nocfo, "upload_file", return_value={"id": 55}), \
                patch.object(bridge_nocfo, "get_draft_invoice", return_value={"id": 940, "status": "DRAFT", "attachments": []}), \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice", return_value={"id": 940, "attachments": [55]}):
            status_ok, _, created = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual(status_ok, 200)
        self.assertTrue(created["ok"])
        self.assertTrue(created["data"]["nocfoConfigured"])
        self.assertEqual(created["data"]["missingEnv"], [])
        self.assertEqual(created["data"]["drafts"][0]["invoiceId"], "940")
        used_creds = cd.call_args.args[0]
        self.assertEqual(used_creds.api_token, stored_tok)
        self.assertEqual(used_creds.business, secret_biz)
        self.assertNotIn(stored_tok, json.dumps(created))
        self.assertNotIn(secret_biz, json.dumps(created))

        # 3. Error path with nocfo auth token scrubs token and business from response
        err = nocfo_client.NocfoHttpError(
            f"NoCFO POST /v1/invoicing/{secret_biz}/invoice/ failed with Token {stored_tok}",
            401,
        )
        with patch.dict(os.environ, {"NOCFO_BUSINESS": secret_biz}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", side_effect=err):
            status_err, _, failed = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False, "forceNew": True},
            )
        self.assertEqual(status_err, 200)
        self.assertFalse(failed["ok"])
        self.assertNotIn(stored_tok, json.dumps(failed))
        self.assertNotIn(secret_biz, json.dumps(failed))

    def test_nocfo_bridge_fails_closed_on_overly_permissive_nocfo_cli_config(self):
        if os.name != "posix":
            self.skipTest("POSIX file permissions test")
        self._approve_kettu_and_side()
        stored_tok = "bridge-open-perms-secret-777"
        self.cli_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        self.cli_cfg_path.write_text(json.dumps({"api_token": stored_tok}), encoding="utf-8")
        self.cli_cfg_path.chmod(0o644)

        with patch.dict(os.environ, {"NOCFO_BUSINESS": "demo-oy"}):
            status, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertFalse(body["data"]["nocfoConfigured"])
        self.assertEqual(body["data"]["code"], "missing_credentials")
        self.assertEqual(body["data"]["missingEnv"], ["NOCFO_API_TOKEN"])
        self.assertIn("chmod 600", body["output"])
        self.assertNotIn(stored_tok, json.dumps(body))
        self.assertNotIn(str(self.home), json.dumps(body))

    def test_nocfo_create_draft_and_idempotent_skip_on_second_call(self):
        self._approve_kettu_and_side()
        secret = "super-secret-nocfo-token-xyz"
        secret_biz = "private-biz-slug-oy"
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": secret, "NOCFO_BUSINESS": secret_biz}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", return_value={"id": 900, "status": "DRAFT"}) as cd, \
                patch.object(bridge_nocfo, "upload_file", return_value={"id": 42, "name": "timesheet.pdf"}) as uf, \
                patch.object(bridge_nocfo, "get_draft_invoice", return_value={"id": 900, "status": "DRAFT", "attachments": []}) as gi, \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice", return_value={"id": 900, "attachments": [42]}) as af:
            status1, _, first = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
            status2, _, second = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual((status1, status2), (200, 200))
        self.assertTrue(first["ok"])
        self.assertEqual(first["data"]["summary"]["created"], 1)
        self.assertEqual(first["data"]["summary"]["attached"], 1)
        self.assertEqual(first["data"]["summary"]["attachmentFailed"], 0)
        self.assertEqual(first["data"]["drafts"][0]["status"], "created")
        self.assertEqual(first["data"]["drafts"][0]["invoiceId"], "900")
        self.assertEqual(first["data"]["drafts"][0]["invoiceStatus"], "DRAFT")
        self.assertEqual(first["data"]["drafts"][0]["attachment"]["status"], "attached")
        self.assertEqual(first["data"]["drafts"][0]["attachment"]["attachmentId"], 42)
        uf.assert_called_once()
        self.assertTrue(uf.call_args.kwargs["content"].startswith(b"%PDF-"))
        gi.assert_called_once()
        af.assert_called_once()
        # Never sends a status field to NoCFO (drafts only)
        sent_payload = cd.call_args.args[1]
        self.assertNotIn("status", sent_payload)
        self.assertTrue(cd.call_args.kwargs.get("idempotency_key"))
        # Second call skips without POSTing again
        self.assertEqual(cd.call_count, 1)
        self.assertEqual(uf.call_count, 1)
        self.assertTrue(second["ok"])
        self.assertEqual(second["data"]["summary"]["skipped"], 1)
        self.assertEqual(second["data"]["drafts"][0]["status"], "skipped")
        self.assertEqual(second["data"]["drafts"][0]["reason"], "already_created")
        self.assertEqual(second["data"]["drafts"][0]["invoiceId"], "900")
        self.assertNotIn(secret, json.dumps(first))
        self.assertNotIn(secret, json.dumps(second))
        self.assertNotIn(secret_biz, json.dumps(first))
        self.assertNotIn(secret_biz, json.dumps(second))

    def test_nocfo_create_surfaces_412_field_errors_and_allows_retry(self):
        self._approve_kettu_and_side()
        err_body = {
            "code": "invoice_preconditions_not_met",
            "field_errors": {
                "receiver.invoicing_street": ["Required"],
                "receiver.contact_business_id": ["Required"],
            },
        }
        err = nocfo_client.NocfoHttpError("HTTP 412", 412, body=err_body)
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", side_effect=[err, {"id": 901, "status": "DRAFT"}]) as cd, \
                patch.object(bridge_nocfo, "upload_file", return_value={"id": 43}), \
                patch.object(bridge_nocfo, "get_draft_invoice", return_value={"id": 901, "status": "DRAFT", "attachments": []}), \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice", return_value={"id": 901, "attachments": [43]}):
            _, _, first = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
            _, _, second = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertFalse(first["ok"])
        d1 = first["data"]["drafts"][0]
        self.assertEqual(d1["status"], "rejected")
        self.assertEqual(d1["reason"], "precondition_failed")
        self.assertEqual(d1["httpStatus"], 412)
        self.assertEqual(d1["fieldErrors"], ["receiver.invoicing_street", "receiver.contact_business_id"])
        self.assertTrue(second["ok"])
        self.assertEqual(second["data"]["drafts"][0]["invoiceId"], "901")
        self.assertEqual(cd.call_count, 2)

    def test_nocfo_unknown_outcome_blocks_and_reuses_idempotency_key_on_force_new(self):
        self._approve_kettu_and_side()
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", side_effect=[TimeoutError("timed out"), {"id": 902, "status": "DRAFT", "attachments": []}]) as cd, \
                patch.object(bridge_nocfo, "upload_file", return_value={"id": 44}), \
                patch.object(bridge_nocfo, "get_draft_invoice", return_value={"id": 902, "status": "DRAFT", "attachments": [501, 502]}), \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice", return_value={"id": 902, "attachments": [501, 502, 44]}) as af:
            _, _, first = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
            _, _, blocked = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
            _, _, retried = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False, "forceNew": True},
            )
        self.assertFalse(first["ok"])
        self.assertEqual(first["data"]["drafts"][0]["status"], "unknown_outcome")
        self.assertEqual(blocked["data"]["drafts"][0]["status"], "skipped")
        self.assertEqual(blocked["data"]["drafts"][0]["reason"], "pending_attempt")
        self.assertTrue(retried["ok"])
        self.assertEqual(retried["data"]["drafts"][0]["invoiceId"], "902")
        self.assertEqual(retried["data"]["drafts"][0]["attachment"]["status"], "attached")
        # Replayed POST had stale attachments:[], but live GET preserved [501, 502].
        self.assertEqual(af.call_args.args[2], [501, 502, 44])
        keys = [c.kwargs["idempotency_key"] for c in cd.call_args_list]
        self.assertEqual(len(keys), 2)
        self.assertEqual(keys[0], keys[1])

    def test_nocfo_attachment_failure_is_partial_success_and_never_retries_draft(self):
        self._approve_kettu_and_side()
        secret = "tok-leak-check-123"
        secret_biz = "secret-biz-leak-456"
        err = nocfo_client.NocfoHttpError(
            f"HTTP 502 for {secret_biz} with {secret}", 502,
        )
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": secret, "NOCFO_BUSINESS": secret_biz}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", return_value={"id": 905, "status": "DRAFT"}) as cd, \
                patch.object(bridge_nocfo, "upload_file", return_value={"id": 88}), \
                patch.object(bridge_nocfo, "get_draft_invoice", return_value={"id": 905, "status": "DRAFT", "attachments": []}), \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice", side_effect=err):
            status1, _, first = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
            status2, _, second = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual((status1, status2), (200, 200))
        self.assertTrue(first["ok"])
        self.assertEqual(first["data"]["code"], "partial_success")
        self.assertEqual(first["data"]["summary"]["created"], 1)
        self.assertEqual(first["data"]["summary"]["attached"], 0)
        self.assertEqual(first["data"]["summary"]["attachmentFailed"], 1)
        d1 = first["data"]["drafts"][0]
        self.assertEqual(d1["status"], "created")
        self.assertEqual(d1["invoiceId"], "905")
        self.assertEqual(d1["attachment"]["status"], "failed")
        self.assertEqual(d1["attachment"]["attachmentId"], 88)
        self.assertIn("905", d1["warning"])
        self.assertIn("88", d1["warning"])
        # Draft creation is NEVER retried on attachment failure, and second call skips.
        self.assertEqual(cd.call_count, 1)
        self.assertEqual(second["data"]["drafts"][0]["status"], "skipped")
        self.assertEqual(second["data"]["drafts"][0]["reason"], "already_created")
        self.assertNotIn(secret, json.dumps(first))
        self.assertNotIn(secret_biz, json.dumps(first))

    def test_nocfo_attach_timesheet_false_skips_upload_and_link(self):
        self._approve_kettu_and_side()
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "create_draft_invoice", return_value={"id": 906, "status": "DRAFT"}), \
                patch.object(bridge_nocfo, "upload_file") as uf, \
                patch.object(bridge_nocfo, "attach_files_to_draft_invoice") as af:
            _, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False, "attachTimesheet": False},
            )
        self.assertTrue(body["ok"])
        uf.assert_not_called()
        af.assert_not_called()
        self.assertEqual(body["data"]["drafts"][0]["attachment"]["status"], "skipped")
        self.assertEqual(body["data"]["summary"]["attached"], 0)

    def test_nocfo_damaged_oplog_fails_closed(self):
        self._approve_kettu_and_side()
        (self.home / ni.OPLOG_FILENAME).write_text("{corrupt\n", encoding="utf-8")
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "create_draft_invoice") as cd:
            _, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertFalse(body["ok"])
        self.assertEqual(body["data"]["code"], "oplog_error")
        cd.assert_not_called()

    def test_reported_rejects_modifying_or_dismissing_per_issue_day(self):
        for key, hrs in (("ABC-1", 1.5), ("ABC-2", 2.0)):
            rt.append_record(
                rt.ReportedTimeRecord(
                    date="2026-11-24",
                    project="kettu-portal",
                    hours=hrs,
                    source="session",
                    state="confirmed",
                    origin_ref=["2026-11-24T0900", "2026-11-24T1300"],
                    issue_key=key,
                ),
                data_dir=self.home,
            )

        # Changing the total on a per-issue day must fail cleanly without losing issue keys.
        status_edit, _, body_edit = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-25",
                        "approved": True,
                        "hours": 1.0,
                        "observedHours": 1.0,
                        "originRef": ["2026-11-25T1000"],
                    },
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 2.5,
                        "observedHours": 3.5,
                        "originRef": ["2026-11-24T0900"],
                    },
                ],
            },
        )
        self.assertEqual(status_edit, 400)
        self.assertIn("ABC-1", body_edit["error"])
        self.assertIn("ABC-2", body_edit["error"])

        # Dismissing a per-issue day must also fail cleanly.
        status_dismiss, _, body_dismiss = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [{"project": "kettu-portal", "day": "2026-11-24", "approved": False}],
            },
        )
        self.assertEqual(status_dismiss, 400)
        self.assertIn("per-issue approvals", body_dismiss["error"])

        active = rt.query(data_dir=self.home, states=rt.REPORTED_STATES)
        self.assertEqual({(r.date, r.issue_key, r.hours) for r in active}, {
            ("2026-11-24", "ABC-1", 1.5),
            ("2026-11-24", "ABC-2", 2.0),
        })

    def test_reported_failed_save_preserves_existing_approval(self):
        status_init, _, body_init = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 2.0,
                        "observedHours": 3.5,
                        "originRef": ["2026-11-24T0900"],
                    }
                ],
            },
        )
        self.assertEqual(status_init, 200)
        self.assertTrue(body_init["ok"])

        with patch.object(rt.os, "replace", side_effect=OSError("No space left on device")):
            status_fail, _, body_fail = self.request(
                "POST",
                "reported",
                {
                    "action": "set",
                    "items": [
                        {
                            "project": "kettu-portal",
                            "day": "2026-11-24",
                            "approved": True,
                            "hours": 3.5,
                            "observedHours": 3.5,
                            "originRef": ["2026-11-24T0900", "2026-11-24T1300"],
                        }
                    ],
                },
            )
        self.assertEqual(status_fail, 200)
        self.assertFalse(body_fail["ok"])
        self.assertIn("No space left on device", body_fail["output"])
        # Original 2.0h approval stays intact and no leftover temp files remain.
        self.assertEqual(
            rt.reported_hours_by_project_day(data_dir=self.home),
            {("kettu-portal", "2026-11-24"): 2.0},
        )
        leftover_tmps = list((self.home / "reported").glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

    def test_nocfo_rechecks_oplog_after_lookups_to_block_concurrent_run(self):
        self._approve_kettu_and_side()

        def contact_while_concurrent_cli_creates(creds, cid):
            ni.record_op(
                ni.NocfoOpRow(
                    marker="gittan:101:2026-11-23:2026-11-29",
                    business="demo-oy",
                    invoice_id="888",
                    contact_id=101,
                    status="created",
                    total_hours=3.5,
                    payload_hash="h",
                    idempotency_key="cli-key",
                ),
                data_dir=self.home,
            )
            return CONTACT_OK

        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", side_effect=contact_while_concurrent_cli_creates), \
                patch.object(bridge_nocfo, "create_draft_invoice") as cd:
            status, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        cd.assert_not_called()
        self.assertEqual(body["data"]["summary"]["skipped"], 1)
        self.assertEqual(body["data"]["drafts"][0]["status"], "skipped")
        self.assertEqual(body["data"]["drafts"][0]["reason"], "already_created")
        self.assertEqual(body["data"]["drafts"][0]["invoiceId"], "888")

    def test_nocfo_rejection_oplog_write_failure_still_returns_results_and_warning(self):
        self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 3.5,
                        "observedHours": 3.5,
                        "originRef": ["2026-11-24T0900"],
                    },
                    {
                        "project": "saimaa-site",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 2.0,
                        "observedHours": 2.0,
                        "originRef": ["2026-11-24T1400"],
                    },
                ],
            },
        )
        real_record_op = ni.record_op

        def fail_on_rejected(row, *args, **kwargs):
            if row.status == "rejected":
                raise OSError("disk full")
            return real_record_op(row, *args, **kwargs)

        err_412 = nocfo_client.NocfoHttpError(
            "HTTP 412",
            412,
            body={"field_errors": {"receiver.invoicing_city": ["Required"]}},
        )
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                patch.object(bridge_nocfo, "record_op", side_effect=fail_on_rejected), \
                patch.object(bridge_nocfo, "create_draft_invoice", side_effect=[{"id": 910, "status": "DRAFT"}, err_412]):
            status, _, body = self.request(
                "POST",
                "nocfo-invoice",
                {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
            )
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["data"]["summary"]["created"], 1)
        self.assertEqual(body["data"]["summary"]["failed"], 1)
        by_contact = {d["contactId"]: d for d in body["data"]["drafts"]}
        self.assertEqual(by_contact[101]["status"], "created")
        self.assertEqual(by_contact[101]["invoiceId"], "910")
        self.assertEqual(by_contact[202]["status"], "rejected")
        self.assertEqual(by_contact[202]["httpStatus"], 412)
        self.assertEqual(by_contact[202]["fieldErrors"], ["receiver.invoicing_city"])
        self.assertIn("disk full", by_contact[202]["warning"])
        # Contact 202 remains pending in the op-log (fail-safe protection retained).
        blocking = ni.blocking_markers("demo-oy", data_dir=self.home)
        self.assertEqual(blocking["gittan:202:2026-11-23:2026-11-29"].status, "pending")

    def test_nocfo_errors_never_leak_business_slug_and_keep_status_and_field_errors(self):
        self._approve_kettu_and_side()
        biz = "secret-biz-slug-99"
        tok = "secret-tok-99"
        env = {"NOCFO_API_TOKEN": tok, "NOCFO_BUSINESS": biz}

        # 1. Product lookup HTTP 401 and transport error containing business path
        prod_http_err = nocfo_client.NocfoHttpError(
            f"NoCFO GET /v1/invoicing/{biz}/product/7/ failed: HTTP 401 unauthorized",
            401,
        )
        prod_net_err = RuntimeError(f"NoCFO GET /v1/invoicing/{biz}/product/7/ failed: timed out")
        for side_effect, expected_status in ((prod_http_err, 401), (prod_net_err, None)):
            with patch.dict(os.environ, env), \
                    patch.object(bridge_nocfo, "get_product", side_effect=side_effect):
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": True, "checkReceiver": True},
                )
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"])
            self.assertEqual(body["data"]["code"], "nocfo_read_error")
            self.assertEqual(body["data"].get("httpStatus"), expected_status)
            if expected_status is not None:
                self.assertIn(f"HTTP {expected_status}", body["output"])
            serialized = json.dumps(body)
            self.assertNotIn(biz, serialized)
            self.assertNotIn(tok, serialized)

        # 2. Contact lookup HTTP 403 and transport error containing business path
        contact_http_err = nocfo_client.NocfoHttpError(
            f"NoCFO GET /v1/business/{biz}/contacts/101/ failed: HTTP 403 forbidden",
            403,
        )
        contact_net_err = RuntimeError(f"NoCFO GET /v1/business/{biz}/contacts/101/ failed: dns failed")
        for side_effect, expected_status in ((contact_http_err, 403), (contact_net_err, None)):
            with patch.dict(os.environ, env), \
                    patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                    patch.object(bridge_nocfo, "get_contact", side_effect=side_effect):
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
                )
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"])
            self.assertEqual(body["data"]["code"], "nocfo_read_error")
            self.assertEqual(body["data"].get("httpStatus"), expected_status)
            if expected_status is not None:
                self.assertIn(f"HTTP {expected_status}", body["output"])
            serialized = json.dumps(body)
            self.assertNotIn(biz, serialized)
            self.assertNotIn(tok, serialized)

        # 3. Create rejection (412 with field_errors and 400 without field_errors)
        err_412 = nocfo_client.NocfoHttpError(
            f"NoCFO POST /v1/invoicing/{biz}/invoice/ failed: HTTP 412 precondition",
            412,
            body={"field_errors": {"receiver.invoicing_street": ["Required"]}},
        )
        err_400 = nocfo_client.NocfoHttpError(
            f"NoCFO POST /v1/invoicing/{biz}/invoice/ failed: HTTP 400 bad request",
            400,
        )
        for err, expected_fields in ((err_412, ["receiver.invoicing_street"]), (err_400, [])):
            with patch.dict(os.environ, env), \
                    patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                    patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                    patch.object(bridge_nocfo, "create_draft_invoice", side_effect=err):
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False},
                )
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"])
            draft = body["data"]["drafts"][0]
            self.assertEqual(draft["status"], "rejected")
            self.assertEqual(draft["httpStatus"], err.status)
            self.assertEqual(draft["fieldErrors"], expected_fields)
            self.assertIn(f"HTTP {err.status}", draft["message"])
            for key in expected_fields:
                self.assertIn(key, draft["message"])
            serialized = json.dumps(body)
            self.assertNotIn(biz, serialized)
            self.assertNotIn(tok, serialized)

        # 4. Create unknown outcome (HTTP 502 and RuntimeError with business path)
        err_502 = nocfo_client.NocfoHttpError(
            f"NoCFO POST /v1/invoicing/{biz}/invoice/ failed: HTTP 502 gateway",
            502,
        )
        net_err = RuntimeError(f"NoCFO POST /v1/invoicing/{biz}/invoice/ failed: reset by peer")
        for idx, (side_effect, expected_status) in enumerate(((err_502, 502), (net_err, None))):
            with patch.dict(os.environ, env), \
                    patch.object(bridge_nocfo, "get_product", return_value=PRODUCT_7), \
                    patch.object(bridge_nocfo, "get_contact", return_value=CONTACT_OK), \
                    patch.object(bridge_nocfo, "create_draft_invoice", side_effect=side_effect):
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": False, "forceNew": idx > 0},
                )
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"])
            draft = body["data"]["drafts"][0]
            self.assertEqual(draft["status"], "unknown_outcome")
            self.assertEqual(draft.get("httpStatus"), expected_status)
            if expected_status is not None:
                self.assertIn(f"HTTP {expected_status}", draft["message"])
            serialized = json.dumps(body)
            self.assertNotIn(biz, serialized)
            self.assertNotIn(tok, serialized)

    def test_nocfo_unreadable_oplog_returns_oplog_error_for_preview_and_create(self):
        self._approve_kettu_and_side()
        oplog = self.home / ni.OPLOG_FILENAME
        # Case 1: Invalid UTF-8 bytes trigger UnicodeDecodeError
        oplog.write_bytes(b"\xff\xfe\x00invalid-utf8")
        for dry_run in (True, False):
            with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                    patch.object(bridge_nocfo, "create_draft_invoice") as cd:
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": dry_run},
                )
            self.assertEqual(status, 200, dry_run)
            self.assertFalse(body["ok"], dry_run)
            self.assertEqual(body["data"]["code"], "oplog_error", dry_run)
            cd.assert_not_called()

        # Case 2: OSError / PermissionError reading the op-log
        oplog.write_text("", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_oplog_read(path_self, *args, **kwargs):
            if path_self == oplog:
                raise PermissionError("Permission denied")
            return orig_read_text(path_self, *args, **kwargs)

        for dry_run in (True, False):
            with patch.dict(os.environ, {"NOCFO_API_TOKEN": "tok", "NOCFO_BUSINESS": "demo-oy"}), \
                    patch.object(Path, "read_text", fail_oplog_read), \
                    patch.object(bridge_nocfo, "create_draft_invoice") as cd:
                status, _, body = self.request(
                    "POST",
                    "nocfo-invoice",
                    {"from": "2026-11-23", "to": "2026-11-29", "dryRun": dry_run},
                )
            self.assertEqual(status, 200, dry_run)
            self.assertFalse(body["ok"], dry_run)
            self.assertEqual(body["data"]["code"], "oplog_error", dry_run)
            cd.assert_not_called()

    def test_reported_rejects_oversized_integers_with_400_and_allows_valid_hours_and_zero_dismiss(self):
        huge = 10**400
        bad_bodies = [
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": huge, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": -huge, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": 2, "observedHours": huge, "originRef": ["a"]}]},
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "approved": False, "hours": huge}]},
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "approved": False, "hours": -huge}]},
        ]
        for body in bad_bodies:
            status, _, resp = self.request("POST", "reported", body)
            self.assertEqual(status, 400, resp)
            self.assertIn("error", resp)

        # Ordinary integer hours and dismissal with hours=0 remain valid.
        status_ok, _, body_ok = self.request(
            "POST",
            "reported",
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "hours": 2, "originRef": ["2026-11-24T0900"]}]},
        )
        self.assertEqual(status_ok, 200, body_ok)
        self.assertTrue(body_ok["ok"])
        self.assertEqual(rt.reported_hours_by_project_day(data_dir=self.home), {("kettu-portal", "2026-11-24"): 2.0})

        status_dis, _, body_dis = self.request(
            "POST",
            "reported",
            {"action": "set", "items": [{"project": "kettu-portal", "day": "2026-11-24", "approved": False, "hours": 0}]},
        )
        self.assertEqual(status_dis, 200, body_dis)
        self.assertTrue(body_dis["ok"])
        self.assertEqual(body_dis["data"]["dismissed"], 1)
        self.assertEqual(rt.reported_hours_by_project_day(data_dir=self.home), {})

    def test_reported_reapproving_dismissed_per_issue_day_restores_issue_keys(self):
        # Seed per-issue records (one confirmed, one edited) then dismiss both (as via CLI).
        originals = [
            rt.ReportedTimeRecord(
                date="2026-11-24",
                project="kettu-portal",
                hours=2.0,
                source="session",
                state="confirmed",
                origin_ref=["2026-11-24T0900"],
                issue_key="KAN-2",
            ),
            rt.ReportedTimeRecord(
                date="2026-11-24",
                project="kettu-portal",
                hours=2.5,
                source="session",
                state="edited",
                edited_from_hours=3.0,
                origin_ref=["2026-11-24T1300"],
                issue_key="KAN-3",
            ),
        ]
        for rec in originals:
            rt.append_record(rec, data_dir=self.home)
            rt.append_record(
                rt.ReportedTimeRecord(
                    date=rec.date,
                    project=rec.project,
                    hours=rec.hours,
                    source=rec.source,
                    state="dismissed",
                    origin_ref=list(rec.origin_ref),
                    edited_from_hours=rec.edited_from_hours,
                    issue_key=rec.issue_key,
                    id=rec.id,
                ),
                data_dir=self.home,
            )
        self.assertEqual(rt.reported_hours_by_project_day(data_dir=self.home), {})

        # Reapproving the matching total + origin refs restores both per-issue records.
        status, _, body = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 4.5,
                        "originRef": ["2026-11-24T0900", "2026-11-24T1300"],
                    }
                ],
            },
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual((body["data"]["confirmed"], body["data"]["edited"], body["data"]["written"]), (1, 1, 2))

        active = rt.query(data_dir=self.home, states=rt.REPORTED_STATES)
        self.assertEqual(
            {(r.issue_key, r.hours, r.state, r.edited_from_hours, tuple(r.origin_ref)) for r in active},
            {
                ("KAN-2", 2.0, "confirmed", None, ("2026-11-24T0900",)),
                ("KAN-3", 2.5, "edited", 3.0, ("2026-11-24T1300",)),
            },
        )

        # Repeating the same approval is an idempotent no-op.
        _, _, repeat = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-24",
                        "approved": True,
                        "hours": 4.5,
                        "originRef": ["2026-11-24T0900", "2026-11-24T1300"],
                    }
                ],
            },
        )
        self.assertEqual((repeat["data"]["already"], repeat["data"]["written"]), (1, 0))

        # A non-matching approval on a different day with no matching split still creates an aggregate record.
        status_agg, _, body_agg = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-25",
                        "approved": True,
                        "hours": 3.0,
                        "originRef": ["2026-11-25T0900"],
                    }
                ],
            },
        )
        self.assertEqual(status_agg, 200, body_agg)
        day25 = [r for r in rt.query(data_dir=self.home, date="2026-11-25", states=rt.REPORTED_STATES)]
        self.assertEqual(len(day25), 1)
        self.assertIsNone(day25[0].issue_key)

    def test_reported_reapproval_handles_branch_duplicate_dismissals_without_losing_issue_links(self):
        # Case 1: Same session dismissed on two different issue branches with the same hours -> ambiguous -> 400.
        for issue in ("KAN-2", "KAN-3"):
            rt.append_record(
                rt.ReportedTimeRecord(
                    date="2026-11-26",
                    project="kettu-portal",
                    hours=2.0,
                    source="session",
                    state="dismissed",
                    origin_ref=["2026-11-26T0900"],
                    issue_key=issue,
                ),
                data_dir=self.home,
            )

        status_amb, _, body_amb = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-26",
                        "approved": True,
                        "hours": 2.0,
                        "originRef": ["2026-11-26T0900"],
                    }
                ],
            },
        )
        self.assertEqual(status_amb, 400, body_amb)
        self.assertIn("KAN-2", body_amb["error"])
        self.assertIn("KAN-3", body_amb["error"])
        self.assertEqual(rt.query(data_dir=self.home, date="2026-11-26", states=rt.REPORTED_STATES), [])

        # Case 2: Duplicate branch dismissal with different hours leaves a unique matching non-overlapping set.
        for issue, hrs, ref in (
            ("KAN-1", 1.0, "2026-11-27T0900"),
            ("KAN-2", 2.0, "2026-11-27T0900"),
            ("KAN-3", 2.5, "2026-11-27T1300"),
        ):
            rt.append_record(
                rt.ReportedTimeRecord(
                    date="2026-11-27",
                    project="kettu-portal",
                    hours=hrs,
                    source="session",
                    state="dismissed",
                    origin_ref=[ref],
                    issue_key=issue,
                ),
                data_dir=self.home,
            )

        status_uniq, _, body_uniq = self.request(
            "POST",
            "reported",
            {
                "action": "set",
                "items": [
                    {
                        "project": "kettu-portal",
                        "day": "2026-11-27",
                        "approved": True,
                        "hours": 4.5,
                        "originRef": ["2026-11-27T0900", "2026-11-27T1300"],
                    }
                ],
            },
        )
        self.assertEqual(status_uniq, 200, body_uniq)
        self.assertTrue(body_uniq["ok"])
        active = rt.query(data_dir=self.home, date="2026-11-27", states=rt.REPORTED_STATES)
        self.assertEqual({(r.issue_key, r.hours) for r in active}, {("KAN-2", 2.0), ("KAN-3", 2.5)})


if __name__ == "__main__":
    unittest.main()
