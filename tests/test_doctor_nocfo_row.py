"""Tests for the read-only NoCFO health check in `gittan doctor`.

Synthetic fixtures only; every network call is mocked.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from rich.table import Table
from typer.testing import CliRunner

from core import doctor_nocfo_row as dnr, nocfo_client
from core.cli import app
from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, WARN_ICON

SECRET_TOKEN = "tok-super-secret-998877"
SECRET_BUSINESS = "alpha-secret-biz-slug"

BUSINESS_OK = {
    "id": 1,
    "name": "Alpha Test Oy",
    "slug": SECRET_BUSINESS,
    "country": "FI",
    "can_invoice": True,
    "has_business_address": True,
    "einvoicing_enabled": True,
    "billing_lock_reason": "",
}

PRODUCT_TAXED = {
    "id": 7,
    "name": "Consulting",
    "unit": "h",
    "amount": 125.5,
    "vat_exclusive_amount": 100.0,
    "vat_inclusive_amount": 125.5,
    "vat_amount": 25.5,
    "vat_rate": 25.5,
    "vat_code": 1,
    "is_vat_inclusive": True,
}

PRODUCT_ZERO_VAT = {
    "id": 8,
    "name": "Export Consulting",
    "unit": "h",
    "amount": 90.0,
    "vat_exclusive_amount": 90.0,
    "vat_inclusive_amount": 90.0,
    "vat_amount": 0.0,
    "vat_rate": 0.0,
    "vat_code": 4,
    "is_vat_inclusive": False,
}

CONTACT_PERSON_READY = {
    "id": 101,
    "type": "PERSON",
    "name": "Customer Alpha",
    "is_invoicing_enabled": True,
    "invoicing_street": "Harbor 1",
    "invoicing_city": "Test City",
    "invoicing_postal_code": "00100",
    "can_be_invoiced": True,
    "can_be_invoiced_via_email": True,
    "can_be_invoiced_via_einvoice": False,
}

CONTACT_BUSINESS_READY = {
    "id": 202,
    "type": "BUSINESS",
    "name": "Customer Beta Oy",
    "contact_business_id": "1234567-8",
    "is_invoicing_enabled": True,
    "invoicing_street": "Dock 2",
    "invoicing_city": "Port Town",
    "invoicing_postal_code": "00200",
    "can_be_invoiced": True,
    "can_be_invoiced_via_email": False,
    "can_be_invoiced_via_einvoice": True,
}


def _make_table() -> tuple[Table, list[tuple]]:
    table = MagicMock(spec=Table)
    rows: list[tuple] = []
    table.add_row.side_effect = lambda *args: rows.append(args)
    return table, rows


def _clean_nocfo_env(**overrides: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in (nocfo_client.ENV_TOKEN, nocfo_client.ENV_BUSINESS, nocfo_client.ENV_BASE_URL)
    }
    env.update(overrides)
    return env


class _IsolatedNocfoTestCase(unittest.TestCase):
    """Isolate tests from any real `~/.config/nocfo-cli/config.json` on the host."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._nocfo_cli_missing_path = Path(tmp.name) / "nonexistent-nocfo-cli.json"
        patcher = patch.object(
            nocfo_client,
            "nocfo_cli_config_path",
            return_value=self._nocfo_cli_missing_path,
        )
        patcher.start()
        self.addCleanup(patcher.stop)


class UnconfiguredAndModeTests(_IsolatedNocfoTestCase):
    def test_auto_unconfigured_skips_gracefully_with_no_network_calls(self):
        table, rows = _make_table()
        with patch.dict(os.environ, _clean_nocfo_env(), clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[{"name": "project-alpha"}])

        self.assertFalse(report.configured)
        self.assertEqual(report.business_status, "na")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "NoCFO")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured (auto)", msg)

    def test_off_mode_skips_even_when_env_and_mappings_exist(self):
        table, rows = _make_table()
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [{"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7}]
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="off", projects=projects)

        self.assertFalse(report.configured)
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "NoCFO")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Disabled (off)", msg)
        self.assertNotIn(SECRET_TOKEN, msg)
        self.assertNotIn(SECRET_BUSINESS, msg)


class CredentialValidationTests(_IsolatedNocfoTestCase):
    def test_missing_token_when_business_is_set(self):
        table, rows = _make_table()
        env = _clean_nocfo_env(NOCFO_BUSINESS=SECRET_BUSINESS)
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])

        self.assertTrue(report.configured)
        self.assertEqual(report.business_status, "fail")
        label, icon, msg = rows[0]
        self.assertEqual(label, "NoCFO")
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("Missing NOCFO_API_TOKEN", msg)
        self.assertNotIn(SECRET_BUSINESS, msg)

    def test_missing_business_when_token_is_set(self):
        table, rows = _make_table()
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN)
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])

        self.assertEqual(report.business_status, "fail")
        _, icon, msg = rows[0]
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("Missing NOCFO_BUSINESS", msg)
        self.assertNotIn(SECRET_TOKEN, msg)

    def test_mappings_present_without_env_warns_without_failing(self):
        table, rows = _make_table()
        projects = [
            {"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-beta", "nocfo_customer_id": 202, "product_id": 8},
        ]
        with patch.dict(os.environ, _clean_nocfo_env(), clear=True):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        self.assertTrue(report.configured)
        self.assertEqual(report.business_status, "warn")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], WARN_ICON)
        self.assertIn("2 project(s)", rows[0][2])
        self.assertEqual(rows[1][0], "NoCFO mappings")
        self.assertEqual(rows[1][1], WARN_ICON)
        self.assertIn("nocfo_customer_id", rows[1][2])
        self.assertIn("nocfo_contact_id", rows[1][2])
        self.assertIn("nocfo_product_id", rows[1][2])

    def test_token_prefix_and_url_business_format_errors_are_flagged_and_redacted(self):
        bad_token = f"Token {SECRET_TOKEN}"
        bad_biz = f"https://app.nocfo.io/{SECRET_BUSINESS}"
        bad_base = "http://user:pass-secret@api.example.test"
        env = _clean_nocfo_env(
            NOCFO_API_TOKEN=bad_token,
            NOCFO_BUSINESS=bad_biz,
            NOCFO_BASE_URL=bad_base,
        )
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])

        self.assertEqual(report.business_status, "fail")
        _, icon, msg = rows[0]
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("https://", msg)
        self.assertIn("NOCFO_API_TOKEN", msg)
        self.assertIn("NOCFO_BUSINESS", msg)
        serialized = json.dumps(report.to_dict())
        for secret in (SECRET_TOKEN, SECRET_BUSINESS, "pass-secret", bad_token, bad_biz):
            self.assertNotIn(secret, msg)
            self.assertNotIn(secret, serialized)

    def test_malformed_bracket_base_url_does_not_crash_and_redacts_secrets(self):
        for bad_base, offline in (
            ("https://[::1", False),
            ("https://[::1", True),
            ("https://alice:pw-secret-42@[::1", True),
        ):
            env = _clean_nocfo_env(
                NOCFO_API_TOKEN=SECRET_TOKEN,
                NOCFO_BUSINESS=SECRET_BUSINESS,
                NOCFO_BASE_URL=bad_base,
            )
            table, rows = _make_table()
            with patch.dict(os.environ, env, clear=True), patch.object(
                dnr, "verify_business_access", side_effect=AssertionError("must not call network")
            ):
                report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[], offline=offline)

            self.assertEqual(report.business_status, "fail")
            self.assertEqual(rows[0][0], "NoCFO")
            self.assertEqual(rows[0][1], FAIL_ICON)
            self.assertIn("NOCFO_BASE_URL must be a valid https:// URL", rows[0][2])
            serialized = json.dumps(report.to_dict())
            for secret in (SECRET_TOKEN, SECRET_BUSINESS, "pw-secret-42"):
                self.assertNotIn(secret, rows[0][2])
                self.assertNotIn(secret, serialized)

        scrubbed = dnr._scrub_secret_variants(
            f"failed with {SECRET_TOKEN} pw-secret-42 for {SECRET_BUSINESS}",
            SECRET_TOKEN,
            SECRET_BUSINESS,
            "https://alice:pw-secret-42@[::1",
        )
        self.assertNotIn(SECRET_TOKEN, scrubbed)
        self.assertNotIn(SECRET_BUSINESS, scrubbed)
        self.assertNotIn("pw-secret-42", scrubbed)

    def test_offline_mode_skips_live_network_calls_and_checks_local_mappings(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [{"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7}]
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", side_effect=AssertionError("must not call network")
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects, offline=True)

        self.assertTrue(report.offline)
        self.assertEqual(report.business_status, "skipped")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1], OK_ICON)
        self.assertIn("--offline", rows[0][2])
        self.assertEqual(rows[1][0], "NoCFO mappings")
        self.assertEqual(rows[1][1], OK_ICON)
        self.assertIn("1 project(s) mapped", rows[1][2])
        serialized = json.dumps(report.to_dict())
        self.assertNotIn(SECRET_TOKEN, serialized)
        self.assertNotIn(SECRET_BUSINESS, serialized)


class LiveAuthAndRedactionTests(_IsolatedNocfoTestCase):
    def _run_http_failure(self, status: int, detail_text: str):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        raw = json.dumps({"detail": detail_text})
        http_err = HTTPError(
            f"https://api-prd.nocfo.io/v1/business/{SECRET_BUSINESS}/",
            status,
            "Error",
            None,
            BytesIO(raw.encode("utf-8")),
        )
        opener = MagicMock()
        opener.open.side_effect = http_err
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            nocfo_client, "build_https_opener", return_value=opener
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])
        return report, rows

    def test_auth_401_fails_cleanly_and_redacts_secrets(self):
        report, rows = self._run_http_failure(
            401, f"invalid token {SECRET_TOKEN} for {SECRET_BUSINESS}"
        )
        self.assertEqual(report.business_status, "fail")
        label, icon, msg = rows[0]
        self.assertEqual(label, "NoCFO")
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("HTTP 401", msg)
        serialized = json.dumps(report.to_dict())
        self.assertNotIn(SECRET_TOKEN, msg)
        self.assertNotIn(SECRET_BUSINESS, msg)
        self.assertNotIn(SECRET_TOKEN, serialized)
        self.assertNotIn(SECRET_BUSINESS, serialized)

    def test_auth_403_fails_cleanly_and_redacts_secrets(self):
        report, rows = self._run_http_failure(
            403, f"forbidden token {SECRET_TOKEN} on /v1/business/{SECRET_BUSINESS}/"
        )
        self.assertEqual(report.business_status, "fail")
        _, icon, msg = rows[0]
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("HTTP 403", msg)
        serialized = json.dumps(report.to_dict())
        self.assertNotIn(SECRET_TOKEN, msg)
        self.assertNotIn(SECRET_BUSINESS, msg)
        self.assertNotIn(SECRET_TOKEN, serialized)
        self.assertNotIn(SECRET_BUSINESS, serialized)

    def test_business_404_reports_slug_not_found_without_leaking_slug(self):
        report, rows = self._run_http_failure(404, f"unknown business {SECRET_BUSINESS}")
        self.assertEqual(report.business_status, "fail")
        _, icon, msg = rows[0]
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("HTTP 404", msg)
        self.assertIn("NOCFO_BUSINESS", msg)
        self.assertNotIn(SECRET_BUSINESS, msg)

    def test_network_error_reports_unreachable_and_redacts_secrets(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr,
            "verify_business_access",
            side_effect=RuntimeError(f"DNS lookup failed for {SECRET_BUSINESS} token={SECRET_TOKEN}"),
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])

        self.assertEqual(report.business_status, "fail")
        _, icon, msg = rows[0]
        self.assertEqual(icon, FAIL_ICON)
        self.assertIn("unreachable", msg.lower())
        serialized = json.dumps(report.to_dict())
        self.assertNotIn(SECRET_TOKEN, msg)
        self.assertNotIn(SECRET_BUSINESS, msg)
        self.assertNotIn(SECRET_TOKEN, serialized)
        self.assertNotIn(SECRET_BUSINESS, serialized)


class HealthyAndReadinessTests(_IsolatedNocfoTestCase):
    def test_healthy_business_products_and_contacts_pass_read_only(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [
            {"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-beta", "nocfo_contact_id": "202", "nocfo_product_id": "8"},
            {"name": "project-archived", "enabled": False, "nocfo_contact_id": 999},
        ]
        methods_seen: list[str] = []

        def fake_open(req, timeout=None):
            methods_seen.append(req.get_method())
            url = req.full_url
            if url.endswith(f"/v1/business/{SECRET_BUSINESS}/"):
                body = BUSINESS_OK
            elif url.endswith(f"/v1/invoicing/{SECRET_BUSINESS}/product/7/"):
                body = PRODUCT_TAXED
            elif url.endswith(f"/v1/invoicing/{SECRET_BUSINESS}/product/8/"):
                body = PRODUCT_ZERO_VAT
            elif url.endswith(f"/v1/business/{SECRET_BUSINESS}/contacts/101/"):
                body = CONTACT_PERSON_READY
            elif url.endswith(f"/v1/business/{SECRET_BUSINESS}/contacts/202/"):
                body = CONTACT_BUSINESS_READY
            else:
                raise AssertionError(f"unexpected URL: {url}")
            resp = MagicMock()
            resp.__enter__.return_value = resp
            resp.read.return_value = json.dumps(body).encode("utf-8")
            return resp

        opener = MagicMock()
        opener.open.side_effect = fake_open
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            nocfo_client, "build_https_opener", return_value=opener
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        # Strictly read-only GET calls only
        self.assertEqual(set(methods_seen), {"GET"})
        self.assertEqual(len(methods_seen), 5)

        self.assertEqual(report.business_status, "ok")
        self.assertEqual(report.mapped_projects, 2)
        self.assertEqual(report.valid_products, 2)
        self.assertEqual(report.total_products, 2)
        self.assertEqual(report.ready_contacts, 2)
        self.assertEqual(report.total_contacts, 2)

        self.assertEqual([r[0] for r in rows], ["NoCFO", "NoCFO mappings", "NoCFO recipients"])
        self.assertTrue(all(r[1] == OK_ICON for r in rows))
        self.assertIn("invoicing ready", rows[0][2])
        self.assertIn("e-invoicing on", rows[0][2])
        self.assertIn("2/2 product(s) valid", rows[1][2])
        self.assertIn("2/2 contact(s) invoice-ready", rows[2][2])
        self.assertIn("1 e-invoice", rows[2][2])
        self.assertIn("1 email", rows[2][2])

        serialized = json.dumps(report.to_dict())
        self.assertNotIn(SECRET_TOKEN, serialized)
        self.assertNotIn(SECRET_BUSINESS, serialized)

    def test_missing_address_and_business_id_surface_http_412_warning(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [
            {"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-beta", "nocfo_contact_id": 202, "nocfo_product_id": 7},
        ]
        missing_addr_contact = {
            "id": 101,
            "type": "PERSON",
            "name": "Customer Alpha",
            "is_invoicing_enabled": True,
            "invoicing_street": "",
            "invoicing_city": None,
            "invoicing_postal_code": "   ",
            "can_be_invoiced": False,
        }
        missing_biz_id_contact = {
            "id": 202,
            "type": "BUSINESS",
            "name": "Customer Beta Oy",
            "is_invoicing_enabled": True,
            "invoicing_street": "Dock 2",
            "invoicing_city": "Port Town",
            "invoicing_postal_code": "00200",
            "contact_business_id": None,
            "can_be_invoiced": False,
        }

        def fake_contact(_creds, cid, timeout=None):
            return {101: missing_addr_contact, 202: missing_biz_id_contact}[cid]

        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", return_value=BUSINESS_OK
        ), patch.object(dnr, "get_product", return_value=PRODUCT_TAXED), patch.object(
            dnr, "get_contact", side_effect=fake_contact
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        self.assertEqual(report.ready_contacts, 0)
        self.assertEqual(report.total_contacts, 2)
        recipients_row = rows[2]
        self.assertEqual(recipients_row[0], "NoCFO recipients")
        self.assertEqual(recipients_row[1], WARN_ICON)
        msg = recipients_row[2]
        self.assertIn("0/2 contact(s) invoice-ready", msg)
        self.assertIn("invoicing_street", msg)
        self.assertIn("invoicing_city", msg)
        self.assertIn("invoicing_postal_code", msg)
        self.assertIn("contact_business_id", msg)
        self.assertIn("HTTP 412 risk", msg)

    def test_contact_can_be_invoiced_false_or_disabled_warns_of_412_risk(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [
            {"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-beta", "nocfo_contact_id": 202, "nocfo_product_id": 7},
        ]
        c101 = {**CONTACT_PERSON_READY, "can_be_invoiced": False}
        c202 = {**CONTACT_BUSINESS_READY, "is_invoicing_enabled": False}

        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", return_value=BUSINESS_OK
        ), patch.object(dnr, "get_product", return_value=PRODUCT_TAXED), patch.object(
            dnr, "get_contact", side_effect=lambda _c, cid, timeout=None: {101: c101, 202: c202}[cid]
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        self.assertEqual(report.ready_contacts, 0)
        recipients_row = rows[2]
        self.assertEqual(recipients_row[1], WARN_ICON)
        self.assertIn("can_be_invoiced=false", recipients_row[2])
        self.assertIn("invoicing disabled", recipients_row[2])
        self.assertIn("HTTP 412 risk", recipients_row[2])

    def test_product_missing_vat_and_rate_fields_warns(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [{"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7}]
        broken_product = {"id": 7, "name": "Consulting", "unit": "h", "amount": None, "vat_rate": None, "vat_code": None}
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", return_value=BUSINESS_OK
        ), patch.object(dnr, "get_product", return_value=broken_product), patch.object(
            dnr, "get_contact", return_value=CONTACT_PERSON_READY
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        self.assertEqual(report.valid_products, 0)
        mappings_row = rows[1]
        self.assertEqual(mappings_row[0], "NoCFO mappings")
        self.assertEqual(mappings_row[1], WARN_ICON)
        self.assertIn("vat_exclusive_amount/amount", mappings_row[2])
        self.assertIn("vat_rate", mappings_row[2])
        self.assertIn("vat_code", mappings_row[2])

    def test_business_invoicing_disabled_and_billing_lock_warn(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        for biz_patch, expected_fragment in (
            ({"can_invoice": False}, "can_invoice=false"),
            ({"has_business_address": False}, "business address is missing"),
            ({"billing_lock_reason": f"overdue on {SECRET_BUSINESS}"}, "billing lock"),
        ):
            table, rows = _make_table()
            with patch.dict(os.environ, env, clear=True), patch.object(
                dnr, "verify_business_access", return_value={**BUSINESS_OK, **biz_patch}
            ):
                report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=[])
            self.assertEqual(report.business_status, "warn")
            self.assertEqual(rows[0][1], WARN_ICON)
            self.assertIn(expected_fragment, rows[0][2])
            self.assertNotIn(SECRET_BUSINESS, rows[0][2])

    def test_on_mode_without_env_fails_and_healthy_without_mappings_shows_na_mappings(self):
        table, rows = _make_table()
        with patch.dict(os.environ, _clean_nocfo_env(), clear=True):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="on", projects=[])
        self.assertTrue(report.configured)
        self.assertEqual(report.business_status, "fail")
        self.assertEqual(rows[0][1], FAIL_ICON)
        self.assertIn("Missing NOCFO_API_TOKEN and NOCFO_BUSINESS", rows[0][2])

        table2, rows2 = _make_table()
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", return_value=BUSINESS_OK
        ):
            report2 = dnr.add_nocfo_doctor_rows(table2, nocfo_mode="auto", projects=[])
        self.assertEqual(report2.business_status, "ok")
        self.assertEqual([r[0] for r in rows2], ["NoCFO", "NoCFO mappings"])
        self.assertEqual(rows2[0][1], OK_ICON)
        self.assertEqual(rows2[1][1], NA_ICON)
        self.assertIn("No projects mapped yet", rows2[1][2])

    def test_invalid_mapping_types_and_missing_remote_product_or_contact_warn(self):
        env = _clean_nocfo_env(NOCFO_API_TOKEN=SECRET_TOKEN, NOCFO_BUSINESS=SECRET_BUSINESS)
        projects = [
            {"name": "project-valid", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-bool", "nocfo_contact_id": True, "nocfo_product_id": 0},
            {"name": "project-half", "nocfo_contact_id": 303},
        ]
        table, rows = _make_table()
        with patch.dict(os.environ, env, clear=True), patch.object(
            dnr, "verify_business_access", return_value=BUSINESS_OK
        ), patch.object(
            dnr, "get_product", side_effect=nocfo_client.NocfoHttpError("HTTP 404", 404)
        ), patch.object(
            dnr, "get_contact", side_effect=nocfo_client.NocfoHttpError("HTTP 404", 404)
        ):
            report = dnr.add_nocfo_doctor_rows(table, nocfo_mode="auto", projects=projects)

        self.assertEqual(report.valid_products, 0)
        self.assertEqual(report.ready_contacts, 0)
        self.assertEqual(rows[1][0], "NoCFO mappings")
        self.assertEqual(rows[1][1], WARN_ICON)
        self.assertIn("project-bool has invalid nocfo_contact_id", rows[1][2])
        self.assertIn("project-bool has invalid nocfo_product_id", rows[1][2])
        self.assertIn("project-half has nocfo_contact_id without nocfo_product_id", rows[1][2])
        self.assertIn("product 7 not found (HTTP 404)", rows[1][2])
        self.assertEqual(rows[2][0], "NoCFO recipients")
        self.assertEqual(rows[2][1], WARN_ICON)
        self.assertIn("contact 101 (project-valid) not found (HTTP 404)", rows[2][2])


class NocfoClientReadOnlyHelperTests(_IsolatedNocfoTestCase):
    def test_timeout_and_invalid_json_are_redacted(self):
        creds = nocfo_client.NocfoCredentials(SECRET_TOKEN, SECRET_BUSINESS)
        opener = MagicMock()
        opener.open.side_effect = TimeoutError(f"timed out hitting {SECRET_BUSINESS} with {SECRET_TOKEN}")
        with patch.object(nocfo_client, "build_https_opener", return_value=opener):
            with self.assertRaises(TimeoutError) as caught:
                nocfo_client.verify_business_access(creds, timeout=3.5)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 3.5)
        msg = str(caught.exception)
        self.assertNotIn(SECRET_TOKEN, msg)
        self.assertNotIn(SECRET_BUSINESS, msg)

        bad_resp = MagicMock()
        bad_resp.__enter__.return_value = bad_resp
        bad_resp.read.return_value = f"<html>{SECRET_TOKEN} {SECRET_BUSINESS}</html>".encode("utf-8")
        opener.open.side_effect = None
        opener.open.return_value = bad_resp
        with patch.object(nocfo_client, "build_https_opener", return_value=opener):
            with self.assertRaises(RuntimeError) as caught_json:
                nocfo_client.verify_business_access(creds, timeout=3.5)
        self.assertIn("invalid JSON", str(caught_json.exception))
        self.assertNotIn(SECRET_TOKEN, str(caught_json.exception))
        self.assertNotIn(SECRET_BUSINESS, str(caught_json.exception))


class NocfoCliFallbackTests(_IsolatedNocfoTestCase):
    def test_uses_nocfo_auth_stored_token_and_redacts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "api_token": SECRET_TOKEN,
                        "base_url": "https://api-alt.nocfo.test",
                    }
                ),
                encoding="utf-8",
            )
            os.chmod(cfg, 0o600)
            seen_creds: list[nocfo_client.NocfoCredentials] = []

            def _fake_verify(creds, **_kwargs):
                seen_creds.append(creds)
                return dict(BUSINESS_OK)

            with patch.object(nocfo_client, "nocfo_cli_config_path", return_value=cfg):
                with patch.dict(
                    os.environ,
                    _clean_nocfo_env(NOCFO_BUSINESS=SECRET_BUSINESS),
                    clear=True,
                ):
                    report = dnr.run_nocfo_doctor_check(
                        nocfo_mode="auto",
                        projects=[],
                        verify_business_fn=_fake_verify,
                    )
        self.assertEqual(report.business_status, "ok")
        self.assertEqual(len(seen_creds), 1)
        self.assertEqual(seen_creds[0].api_token, SECRET_TOKEN)
        self.assertEqual(seen_creds[0].base_url, "https://api-alt.nocfo.test")
        for row in report.rows:
            self.assertNotIn(SECRET_TOKEN, row.detail)
            self.assertNotIn(SECRET_BUSINESS, row.detail)

    def test_nocfo_auth_token_without_business_reports_missing_business_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"api_token": SECRET_TOKEN}), encoding="utf-8")
            os.chmod(cfg, 0o600)
            with patch.object(nocfo_client, "nocfo_cli_config_path", return_value=cfg):
                with patch.dict(os.environ, _clean_nocfo_env(), clear=True):
                    report = dnr.run_nocfo_doctor_check(nocfo_mode="auto", projects=[])
        self.assertEqual(report.business_status, "fail")
        self.assertIn("Missing NOCFO_BUSINESS (token found via nocfo auth)", report.rows[0].detail)
        self.assertNotIn("Missing NOCFO_API_TOKEN", report.rows[0].detail)
        self.assertNotIn(SECRET_TOKEN, report.rows[0].detail)

    @unittest.skipIf(os.name == "nt", "POSIX file mode check only")
    def test_insecure_nocfo_cli_config_surfaces_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps({"api_token": SECRET_TOKEN}), encoding="utf-8")
            os.chmod(cfg, 0o644)
            with patch.object(nocfo_client, "nocfo_cli_config_path", return_value=cfg):
                with patch.dict(
                    os.environ,
                    _clean_nocfo_env(NOCFO_BUSINESS=SECRET_BUSINESS),
                    clear=True,
                ):
                    report = dnr.run_nocfo_doctor_check(nocfo_mode="auto", projects=[])
        self.assertEqual(report.business_status, "fail")
        self.assertIn("Missing NOCFO_API_TOKEN", report.rows[0].detail)
        self.assertIn("permissions", report.rows[0].detail.lower())
        self.assertNotIn(SECRET_TOKEN, report.rows[0].detail)
        self.assertNotIn(SECRET_BUSINESS, report.rows[0].detail)


class DoctorCliNocfoIntegrationTests(_IsolatedNocfoTestCase):
    def test_cli_doctor_supports_nocfo_off_and_offline_flags(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "timelog_projects.json"
            wl = tmp_path / "TIMELOG.md"
            wl.write_text("# TIMELOG\n", encoding="utf-8")
            cfg.write_text(
                json.dumps(
                    {
                        "worklog": str(wl),
                        "projects": [
                            {"name": "project-alpha", "nocfo_contact_id": 101, "nocfo_product_id": 7}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            env = _clean_nocfo_env(
                GITTAN_PROJECTS_CONFIG=str(cfg),
                NOCFO_API_TOKEN=SECRET_TOKEN,
                NOCFO_BUSINESS=SECRET_BUSINESS,
            )
            with patch.dict(os.environ, env, clear=True):
                res_offline = runner.invoke(app, ["doctor", "--offline"])
                self.assertEqual(res_offline.exit_code, 0, msg=res_offline.output)
                self.assertIn("NoCFO", res_offline.output)
                self.assertIn("--offline", res_offline.output)
                self.assertNotIn(SECRET_TOKEN, res_offline.output)
                self.assertNotIn(SECRET_BUSINESS, res_offline.output)

                res_off = runner.invoke(app, ["doctor", "--nocfo", "off"])
                self.assertEqual(res_off.exit_code, 0, msg=res_off.output)
                self.assertIn("Disabled (off)", res_off.output)
                self.assertNotIn(SECRET_TOKEN, res_off.output)
                self.assertNotIn(SECRET_BUSINESS, res_off.output)

                res_bad = runner.invoke(app, ["doctor", "--nocfo", "bogus"])
                self.assertNotEqual(res_bad.exit_code, 0)
                self.assertIn("Expected one of: auto, on, off", res_bad.output)

    def test_cli_doctor_offline_skips_gh_and_survives_malformed_nocfo_url(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "timelog_projects.json"
            wl = tmp_path / "TIMELOG.md"
            wl.write_text("# TIMELOG\n", encoding="utf-8")
            cfg.write_text(json.dumps({"worklog": str(wl), "projects": []}), encoding="utf-8")
            env = _clean_nocfo_env(
                GITTAN_PROJECTS_CONFIG=str(cfg),
                GITHUB_USER="example-user",
                GITHUB_TOKEN="",
                NOCFO_API_TOKEN=SECRET_TOKEN,
                NOCFO_BUSINESS=SECRET_BUSINESS,
                NOCFO_BASE_URL="https://[::1",
            )
            with patch.dict(os.environ, env, clear=True), patch(
                "core.doctor_source_rows.probe_gh_cli_auth",
                side_effect=AssertionError("must not call gh in --offline mode"),
            ), patch.object(
                dnr,
                "verify_business_access",
                side_effect=AssertionError("must not call NoCFO in --offline mode"),
            ):
                res = runner.invoke(app, ["doctor", "--offline"])

            self.assertEqual(res.exit_code, 0, msg=res.output)
            self.assertIn("GitHub CLI (gh)", res.output)
            self.assertIn("Live auth check skipped (--offline)", res.output)
            self.assertIn("NOCFO_BASE_URL must be a valid https://", res.output)
            self.assertNotIn(SECRET_TOKEN, res.output)
            self.assertNotIn(SECRET_BUSINESS, res.output)


if __name__ == "__main__":
    unittest.main()
