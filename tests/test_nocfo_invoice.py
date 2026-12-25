"""Tests for `gittan nocfo-invoice` — NoCFO draft invoices from approved hours.

Synthetic data only; every network call is mocked.
"""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import unittest
import zlib
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from typer.testing import CliRunner

from core import (
    cli_nocfo_invoice as cli_mod,
    invoiced_time,
    nocfo_client,
    nocfo_invoice as ni,
    nocfo_timesheet as nt,
    reported_time as rt,
)
from core.cli import app

# Synthetic NoCFO product record (shape from NoCFO's OpenAPI Product schema).
PRODUCT = {
    "id": 7, "name": "Consulting", "unit": "h", "amount": 119.23, "is_vat_inclusive": True,
    "vat_exclusive_amount": 95.0, "vat_inclusive_amount": 119.23, "vat_rate": 25.5, "vat_code": 1,
}

CONTACT = {
    "id": 101, "type": "PERSON", "name": "Kettu Logistics",
    "invoicing_street": "Harbor 1", "invoicing_city": "Test City", "invoicing_postal_code": "00100",
}

PROJECTS = [
    {"name": "Kettu Logistics", "nocfo_contact_id": 101, "nocfo_product_id": 7},
    {"name": "Saimaa Studio", "nocfo_contact_id": "202", "nocfo_product_id": "8"},
    {"name": "Side project"},
]


class BuildDraftsTests(unittest.TestCase):
    def setUp(self):
        self.mapping = ni.build_mapping(PROJECTS)

    def test_receiver_fields_skip_email_and_require_business_id_for_companies(self):
        person = {"type": "PERSON", "invoicing_street": "Harbor 1", "invoicing_city": "Test City",
                  "invoicing_postal_code": "00100"}
        self.assertEqual(ni.missing_receiver_fields(person), [])
        company = {**person, "type": "BUSINESS", "invoicing_email": "billing@example.test"}
        self.assertEqual(ni.missing_receiver_fields(company), ["contact_business_id"])
        empty = {"type": "PERSON", "invoicing_street": "  "}
        self.assertEqual(
            ni.missing_receiver_fields(empty),
            ["invoicing_street", "invoicing_city", "invoicing_postal_code"],
        )

    def test_mapping_needs_contact_and_product(self):
        self.assertEqual(set(self.mapping), {"Kettu Logistics", "Saimaa Studio"})
        self.assertEqual(self.mapping["Saimaa Studio"], ni.NocfoMapping(202, 8))

    def test_one_draft_per_contact_one_row_per_project_day(self):
        approved = {
            ("Kettu Logistics", "2026-11-20"): 3.5,
            ("Kettu Logistics", "2026-11-19"): 2.0,
            ("Saimaa Studio", "2026-11-20"): 1.25,
            ("Side project", "2026-11-20"): 4.0,
            ("Uncategorized", "2026-11-20"): 0.5,
            ("Kettu Logistics", "2026-10-01"): 9.0,  # outside the period
        }
        drafts, unmapped = ni.build_drafts(
            approved, self.mapping, "2026-11-16", "2026-11-22", invoicing_date="2026-11-23"
        )
        self.assertEqual([d.contact_id for d in drafts], [101, 202])
        kettu = drafts[0]
        self.assertEqual(kettu.total_hours, 5.5)
        self.assertEqual([r.day for r, _ in kettu.rows], ["2026-11-19", "2026-11-20"])
        self.assertEqual(unmapped, {"Side project": 4.0, "Uncategorized": 0.5})

    def test_payload_hours_are_quantity_and_price_comes_from_product(self):
        drafts, _ = ni.build_drafts(
            {("Kettu Logistics", "2026-11-20"): 3.5}, self.mapping,
            "2026-11-20", "2026-11-20", invoicing_date="2026-11-23",
        )
        body = drafts[0].payload({7: PRODUCT}, payment_condition_days=21)
        self.assertEqual(body["receiver"], 101)
        self.assertEqual(body["invoicing_date"], "2026-11-23")
        self.assertEqual(body["payment_condition_days"], 21)
        self.assertNotIn("status", body)
        self.assertEqual(body["rows"], [{
            "name": "Consulting", "unit": "h", "vat_rate": 25.5, "vat_code": 1,
            "amount": 95.0,  # VAT-exclusive unit price from the product, not the hours
            "product": 7,
            "product_count": 3.5,
            "description": "2026-11-20 · Kettu Logistics",
        }])

    def test_project_filter(self):
        drafts, _ = ni.build_drafts(
            {("Kettu Logistics", "2026-11-20"): 1.0, ("Saimaa Studio", "2026-11-20"): 1.0},
            self.mapping, "2026-11-20", "2026-11-20", project_filter="Saimaa Studio",
        )
        self.assertEqual([d.contact_id for d in drafts], [202])


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cli_cfg_path = Path(self.tmp.name) / ".config" / "nocfo-cli" / "config.json"
        self.cfg_patch = patch.object(nocfo_client, "nocfo_cli_config_path", return_value=self.cli_cfg_path)
        self.cfg_patch.start()
        # Keep a developer's real ~/.gittan/nocfo.json out of these tests.
        self.store_patch = patch(
            "core.nocfo_store.nocfo_store_path",
            return_value=Path(self.tmp.name) / ".gittan" / "nocfo.json",
        )
        self.store_patch.start()

    def tearDown(self):
        self.store_patch.stop()
        self.cfg_patch.stop()
        self.tmp.cleanup()

    def _write_cli_config(self, payload: object, *, mode: int = 0o600) -> Path:
        self.cli_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, bytes):
            self.cli_cfg_path.write_bytes(payload)
        elif isinstance(payload, str):
            self.cli_cfg_path.write_text(payload, encoding="utf-8")
        else:
            self.cli_cfg_path.write_text(json.dumps(payload), encoding="utf-8")
        self.cli_cfg_path.chmod(mode)
        return self.cli_cfg_path

    def test_credentials_from_env_and_repr_hides_token(self):
        env = {"NOCFO_API_TOKEN": "secret-token", "NOCFO_BUSINESS": "demo-oy"}
        with patch.dict(os.environ, env, clear=True):
            creds = nocfo_client.resolve_nocfo_credentials()
        self.assertEqual(creds.business, "demo-oy")
        self.assertEqual(creds.base_url, nocfo_client.DEFAULT_BASE_URL)
        self.assertNotIn("secret-token", repr(creds))
        self.assertNotIn("demo-oy", repr(creds))

    def test_missing_business_means_no_credentials(self):
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "t"}, clear=True):
            self.assertIsNone(nocfo_client.resolve_nocfo_credentials())

    def test_credentials_fallback_to_nocfo_cli_config_and_env_takes_precedence(self):
        stored_tok = "nocfo-cli-stored-token-1234"
        self._write_cli_config({
            "api_token": f"  {stored_tok}  ",
            "base_url": "https://api-staging.nocfo.io/",
            "output_format": "json",
        })

        # Fallback: token + base_url from nocfo auth config, business from env
        with patch.dict(os.environ, {"NOCFO_BUSINESS": "demo-oy"}, clear=True):
            status = nocfo_client.inspect_nocfo_credentials()
        self.assertEqual(status.token_source, "nocfo_cli")
        self.assertEqual(status.missing, ())
        self.assertIsNone(status.config_warning)
        self.assertIsNotNone(status.credentials)
        self.assertEqual(status.credentials.api_token, stored_tok)
        self.assertEqual(status.credentials.business, "demo-oy")
        self.assertEqual(status.credentials.base_url, "https://api-staging.nocfo.io")
        self.assertNotIn(stored_tok, repr(status))
        self.assertNotIn(stored_tok, repr(status.credentials))

        # Env precedence: NOCFO_API_TOKEN and NOCFO_BASE_URL override nocfo auth config
        with patch.dict(
            os.environ,
            {
                "NOCFO_API_TOKEN": "env-token-9999",
                "NOCFO_BUSINESS": "env-oy",
                "NOCFO_BASE_URL": "https://api-custom.nocfo.io/",
            },
            clear=True,
        ):
            env_status = nocfo_client.inspect_nocfo_credentials()
        self.assertEqual(env_status.token_source, "env")
        self.assertEqual(env_status.credentials.api_token, "env-token-9999")
        self.assertEqual(env_status.credentials.business, "env-oy")
        self.assertEqual(env_status.credentials.base_url, "https://api-custom.nocfo.io")

        # Partial override: env token + env business + stored base_url when NOCFO_BASE_URL unset
        with patch.dict(
            os.environ,
            {"NOCFO_API_TOKEN": "env-token-9999", "NOCFO_BUSINESS": "env-oy"},
            clear=True,
        ):
            partial = nocfo_client.inspect_nocfo_credentials()
        self.assertEqual(partial.token_source, "env")
        self.assertEqual(partial.credentials.api_token, "env-token-9999")
        self.assertEqual(partial.credentials.base_url, "https://api-staging.nocfo.io")

        # CLI flags beat both env and nocfo auth config
        with patch.dict(
            os.environ,
            {"NOCFO_API_TOKEN": "env-token-9999", "NOCFO_BUSINESS": "env-oy"},
            clear=True,
        ):
            flag_status = nocfo_client.inspect_nocfo_credentials(
                token="flag-token-7777",
                business="flag-oy",
                base_url="https://api-flag.nocfo.io/",
            )
        self.assertEqual(flag_status.token_source, "flag")
        self.assertEqual(flag_status.credentials.api_token, "flag-token-7777")
        self.assertEqual(flag_status.credentials.business, "flag-oy")
        self.assertEqual(flag_status.credentials.base_url, "https://api-flag.nocfo.io")

        # Token from nocfo auth + business from CLI flag (no env vars at all)
        with patch.dict(os.environ, {}, clear=True):
            flag_biz = nocfo_client.inspect_nocfo_credentials(business="flag-only-oy")
        self.assertEqual(flag_biz.token_source, "nocfo_cli")
        self.assertEqual(flag_biz.credentials.api_token, stored_tok)
        self.assertEqual(flag_biz.credentials.business, "flag-only-oy")

    def test_partial_missing_credentials_reports_only_missing_piece(self):
        # Token in nocfo auth store, but NOCFO_BUSINESS unset -> only business missing
        self._write_cli_config({"api_token": "stored-token-1234"})
        with patch.dict(os.environ, {}, clear=True):
            status = nocfo_client.inspect_nocfo_credentials()
        self.assertIsNone(status.credentials)
        self.assertEqual(status.token_source, "nocfo_cli")
        self.assertEqual(status.missing, ("NOCFO_BUSINESS",))
        msg = nocfo_client.missing_credentials_message(status)
        self.assertIn("NOCFO_BUSINESS", msg)
        self.assertNotIn("NOCFO_API_TOKEN", msg)
        self.assertNotIn("stored-token-1234", msg)

        # Env token set, NOCFO_BUSINESS unset -> only business missing
        with patch.dict(os.environ, {"NOCFO_API_TOKEN": "env-token-5678"}, clear=True):
            env_only = nocfo_client.inspect_nocfo_credentials()
        self.assertIsNone(env_only.credentials)
        self.assertEqual(env_only.token_source, "env")
        self.assertEqual(env_only.missing, ("NOCFO_BUSINESS",))

        # NOCFO_BUSINESS set, no token anywhere -> only token missing with nocfo auth hint
        self.cli_cfg_path.unlink()
        with patch.dict(os.environ, {"NOCFO_BUSINESS": "demo-oy"}, clear=True):
            biz_only = nocfo_client.inspect_nocfo_credentials()
        self.assertIsNone(biz_only.credentials)
        self.assertIsNone(biz_only.token_source)
        self.assertEqual(biz_only.missing, ("NOCFO_API_TOKEN",))
        biz_msg = nocfo_client.missing_credentials_message(biz_only)
        self.assertIn("nocfo auth configure", biz_msg)
        self.assertIn("NOCFO_API_TOKEN", biz_msg)
        self.assertNotIn("NOCFO_BUSINESS", biz_msg)

    def test_nocfo_cli_config_fails_closed_on_corrupt_unsafe_or_unreadable_files(self):
        # 1. Missing file -> empty, no warning
        cfg = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
        self.assertIsNone(cfg.api_token)
        self.assertIsNone(cfg.warning)

        # 2. Corrupt JSON, invalid UTF-8, non-object JSON, whitespace/non-string token
        bad_payloads = (
            "{not json",
            b"\xff\xfe\x00",
            json.dumps(["not", "an", "object"]),
            json.dumps({"api_token": "has whitespace"}),
            json.dumps({"api_token": "tok\r\nX-Injected: 1"}),
            json.dumps({"api_token": 12345678}),
        )
        for payload in bad_payloads:
            self._write_cli_config(payload, mode=0o600)
            loaded = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
            self.assertIsNone(loaded.api_token, payload)
            self.assertTrue(loaded.warning, payload)

        # 3. Non-HTTPS or malformed base_url is ignored while valid token still loads
        for bad_url in (
            "http://api.nocfo.io",
            "https://user:pass@api.nocfo.io",
            "https://api.nocfo.io?x=1",
            "https://[::1",
            "https://api.nocfo.io:notaport",
            42,
        ):
            self._write_cli_config({"api_token": "valid-tok-1234", "base_url": bad_url}, mode=0o600)
            loaded = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
            self.assertEqual(loaded.api_token, "valid-tok-1234", bad_url)
            self.assertIsNone(loaded.base_url, bad_url)
            self.assertNotIn("valid-tok-1234", repr(loaded))

        # 4. Overly permissive permissions (POSIX) -> fail closed with chmod 600 hint
        if os.name == "posix":
            for bad_mode in (0o644, 0o660, 0o604):
                self._write_cli_config({"api_token": "leaked-if-read-9999"}, mode=bad_mode)
                loaded = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
                self.assertIsNone(loaded.api_token, oct(bad_mode))
                self.assertIn("chmod 600", loaded.warning or "")
                self.assertNotIn("leaked-if-read-9999", loaded.warning or "")

            # 5. Foreign owner UID -> fail closed
            self._write_cli_config({"api_token": "foreign-owner-tok-1234"}, mode=0o600)
            real_fstat = os.fstat

            def fake_fstat(fd):
                st = real_fstat(fd)
                fake = MagicMock(wraps=st)
                fake.st_mode = st.st_mode
                fake.st_size = st.st_size
                fake.st_uid = os.geteuid() + 1
                return fake

            with patch.object(nocfo_client.os, "fstat", side_effect=fake_fstat):
                loaded = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
            self.assertIsNone(loaded.api_token)
            self.assertIn("not owned", loaded.warning or "")

        # 6. Symlink -> fail closed
        target = Path(self.tmp.name) / "real_config.json"
        target.write_text(json.dumps({"api_token": "symlink-tok-1234"}), encoding="utf-8")
        target.chmod(0o600)
        self.cli_cfg_path.unlink()
        self.cli_cfg_path.symlink_to(target)
        loaded_link = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
        self.assertIsNone(loaded_link.api_token)
        self.assertIn("symbolic link", loaded_link.warning or "")
        self.cli_cfg_path.unlink()

        # 7. Directory at config path -> fail closed
        self.cli_cfg_path.mkdir()
        loaded_dir = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
        self.assertIsNone(loaded_dir.api_token)
        self.assertIn("regular file", loaded_dir.warning or "")
        self.cli_cfg_path.rmdir()

        # 8. FIFO (named pipe) -> fail closed without blocking
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.cli_cfg_path, 0o600)
            loaded_fifo = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
            self.assertIsNone(loaded_fifo.api_token)
            self.assertIn("regular file", loaded_fifo.warning or "")
            self.cli_cfg_path.unlink()

        # 9. Oversized file -> fail closed
        self._write_cli_config("{" + (" " * (nocfo_client._MAX_CLI_CONFIG_BYTES + 10)) + "}", mode=0o600)
        loaded_big = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
        self.assertIsNone(loaded_big.api_token)
        self.assertIn("large", loaded_big.warning or "")

        # 10. Unreadable file (PermissionError) -> fail closed
        self._write_cli_config({"api_token": "unreadable-tok-1234"}, mode=0o600)
        with patch.object(nocfo_client.os, "open", side_effect=PermissionError("denied")):
            loaded_unreadable = nocfo_client.load_nocfo_cli_config(self.cli_cfg_path)
        self.assertIsNone(loaded_unreadable.api_token)
        self.assertIn("Could not read", loaded_unreadable.warning or "")

    def test_redact_credentials_scrubs_token_loaded_from_nocfo_cli(self):
        stored_tok = "nocfo-auth-secret+tok/99"
        biz_slug = "private-customer-oy"
        self._write_cli_config({"api_token": stored_tok}, mode=0o600)
        with patch.dict(os.environ, {"NOCFO_BUSINESS": biz_slug}, clear=True):
            creds = nocfo_client.resolve_nocfo_credentials()
        self.assertIsNotNone(creds)
        raw = (
            f"Authorization: Token {stored_tok} Bearer {stored_tok} "
            f"raw={stored_tok} enc=nocfo-auth-secret%2Btok%2F99 "
            f"/v1/invoicing/{biz_slug}/invoice/ ({biz_slug})"
        )
        scrubbed = nocfo_client.redact_credentials(raw, creds)
        self.assertNotIn(stored_tok, scrubbed)
        self.assertNotIn("nocfo-auth-secret%2Btok%2F99", scrubbed)
        self.assertNotIn(biz_slug, scrubbed)
        self.assertIn("Token [REDACTED]", scrubbed)
        self.assertIn("Bearer [REDACTED]", scrubbed)
        self.assertIn("/v1/invoicing/{business}/invoice/", scrubbed)

    def test_refuses_payload_that_sets_status(self):
        creds = nocfo_client.NocfoCredentials("t", "demo-oy")
        with self.assertRaises(ValueError):
            nocfo_client.create_draft_invoice(creds, {"status": "ACCEPTED"})

    def test_create_posts_to_draft_endpoint_with_token_header(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 55, "status": "DRAFT"}) as req:
            out = nocfo_client.create_draft_invoice(creds, {"receiver": 1, "rows": []})
        self.assertEqual(out["id"], 55)
        req.assert_called_once_with(creds, "POST", "/v1/invoicing/demo-oy/invoice/", {"receiver": 1, "rows": []}, None)

    def test_create_sends_idempotency_key_header(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 55}) as req:
            nocfo_client.create_draft_invoice(creds, {"receiver": 1}, idempotency_key="k-1")
        self.assertEqual(req.call_args.args[4], {"Idempotency-Key": "k-1"})

    def test_only_refusing_4xx_counts_as_not_created(self):
        verdict = {code: nocfo_client.NocfoHttpError("x", code).definitely_not_created
                   for code in (400, 401, 403, 404, 408, 409, 412, 422, 429, 500, 502, 504)}
        self.assertEqual({c for c, v in verdict.items() if v}, {400, 401, 403, 404, 412, 422, 429})

    def test_get_contact_reads_the_business_contact(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 101, "type": "PERSON"}) as req:
            out = nocfo_client.get_contact(creds, 101)
        self.assertEqual(out["id"], 101)
        req.assert_called_once_with(creds, "GET", "/v1/business/demo-oy/contacts/101/")

    def test_long_rejection_keeps_field_keys_past_the_message_cut(self):
        marker = "LATE_FIELD_MARKER"
        raw = json.dumps({
            "message": "A" * 480,
            "field_errors": {
                "receiver.invoicing_street": [marker],
                "receiver.contact_business_id": [marker],
            },
        })
        self.assertGreater(raw.find(marker), nocfo_client._ERROR_DETAIL_LIMIT)
        http_error = HTTPError(
            "https://api-prd.nocfo.io/v1/invoicing/demo-oy/invoice/",
            412, "Precondition Failed", None, BytesIO(raw.encode("utf-8")),
        )
        opener = MagicMock()
        opener.open.side_effect = http_error
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "build_https_opener", return_value=opener):
            with self.assertRaises(nocfo_client.NocfoHttpError) as caught:
                nocfo_client._request(creds, "POST", "/v1/invoicing/demo-oy/invoice/", {"receiver": 1})
        err = caught.exception
        self.assertEqual(err.status, 412)
        self.assertEqual(
            err.field_error_keys(),
            ["receiver.invoicing_street", "receiver.contact_business_id"],
        )
        self.assertNotIn(marker, str(err))

    def test_field_error_keys_follow_the_response_object(self):
        err = nocfo_client.NocfoHttpError("HTTP 412", 412, body={
            "field_errors": {"receiver.invoicing_city": ["required"], "receiver.invoicing_street": ["required"]},
        })
        self.assertEqual(err.field_error_keys(), ["receiver.invoicing_city", "receiver.invoicing_street"])
        self.assertEqual(nocfo_client.NocfoHttpError("HTTP 400", 400).field_error_keys(), [])

    def test_client_has_no_accept_or_send_calls(self):
        public = {name for name in dir(nocfo_client) if not name.startswith("_")}
        self.assertFalse({n for n in public if "accept" in n or "send" in n})

    def test_upload_file_sends_multipart_with_idempotency_key(self):
        creds = nocfo_client.NocfoCredentials("secret-tok", "secret-biz")
        with patch.object(nocfo_client, "_request_multipart", return_value={"id": 42, "name": "timesheet.pdf"}) as req:
            out = nocfo_client.upload_file(
                creds,
                filename="timesheet.pdf",
                content=b"%PDF-1.4 sample",
                idempotency_key="k-1:timesheet",
            )
        self.assertEqual(out["id"], 42)
        req.assert_called_once_with(
            creds,
            "/v1/business/secret-biz/file_upload/",
            fields={"name": "timesheet.pdf", "type": "application/pdf"},
            files={"file": ("timesheet.pdf", b"%PDF-1.4 sample", "application/pdf")},
            extra_headers={"Idempotency-Key": "k-1:timesheet"},
        )

    def test_multipart_encoder_formats_fields_and_binary_file(self):
        body, ctype = nocfo_client._encode_multipart_form_data(
            {"name": 'bad"name\r\n.pdf', "type": "application/pdf"},
            {"file": ("report.pdf", b"%PDF-1.4\x00body", "application/pdf")},
        )
        self.assertTrue(ctype.startswith("multipart/form-data; boundary=----gittan-"))
        self.assertIn(b'name="name"\r\n\r\nbad"name\r\n.pdf', body)
        self.assertIn(b'filename="report.pdf"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4\x00body', body)

    def test_get_draft_invoice_reads_invoice_detail(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 55, "status": "DRAFT", "attachments": [10]}) as req:
            out = nocfo_client.get_draft_invoice(creds, 55)
        self.assertEqual(out["attachments"], [10])
        req.assert_called_once_with(creds, "GET", "/v1/invoicing/demo-oy/invoice/55/")

    def test_get_draft_invoice_forwards_custom_timeout_and_rejects_expired_budget(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 55, "status": "DRAFT"}) as req:
            nocfo_client.get_draft_invoice(creds, 55, timeout=3.5)
        req.assert_called_once_with(creds, "GET", "/v1/invoicing/demo-oy/invoice/55/", timeout=3.5)

        with patch.object(nocfo_client, "build_https_opener") as build_opener:
            with self.assertRaises(TimeoutError):
                nocfo_client.get_draft_invoice(creds, 55, timeout=0)
        build_opener.assert_not_called()

    def test_attach_files_to_draft_invoice_patches_only_attachments(self):
        creds = nocfo_client.NocfoCredentials("t0k", "demo-oy")
        with patch.object(nocfo_client, "_request", return_value={"id": 55, "attachments": [10, 42]}) as req:
            out = nocfo_client.attach_files_to_draft_invoice(creds, 55, [10, 42, 10])
        self.assertEqual(out["attachments"], [10, 42])
        req.assert_called_once_with(
            creds,
            "PATCH",
            "/v1/invoicing/demo-oy/invoice/55/",
            {"attachments": [10, 42]},
        )

    def test_http_errors_never_leak_token_or_business_slug(self):
        secret_tok = "tok-ultra-secret-999"
        secret_biz = "private-biz-slug-777"
        raw = json.dumps({"detail": f"denied for {secret_biz} with {secret_tok}"})
        http_error = HTTPError(
            f"https://api-prd.nocfo.io/v1/business/{secret_biz}/file_upload/",
            403, "Forbidden", None, BytesIO(raw.encode("utf-8")),
        )
        opener = MagicMock()
        opener.open.side_effect = http_error
        creds = nocfo_client.NocfoCredentials(secret_tok, secret_biz)
        with patch.object(nocfo_client, "build_https_opener", return_value=opener):
            with self.assertRaises(nocfo_client.NocfoHttpError) as caught:
                nocfo_client.upload_file(creds, filename="a.pdf", content=b"%PDF-1.4")
        msg = str(caught.exception)
        self.assertNotIn(secret_tok, msg)
        self.assertNotIn(secret_biz, msg)
        self.assertIn("/v1/business/{business}/file_upload/", msg)


def _extract_pdf_pages(pdf_bytes: bytes) -> list[str]:
    """Decode ReportLab PDF content streams with stdlib only and return text per page."""
    objects = {
        int(m.group(1)): m.group(2)
        for m in re.finditer(rb"(\d+)\s+0\s+obj\b(.*?)\bendobj\b", pdf_bytes, re.S)
    }

    def decode_stream(obj_body: bytes) -> str:
        match = re.search(rb"<<(.*?)>>\s*stream\r?\n(.*?)endstream", obj_body, re.S)
        if not match:
            return ""
        hdr, raw = match.group(1), match.group(2).strip()
        if b"ASCII85Decode" in hdr:
            raw = base64.a85decode(raw, adobe=True)
        if b"FlateDecode" in hdr:
            raw = zlib.decompress(raw)
        return raw.decode("latin-1", errors="replace")

    def stream_text(content: str) -> str:
        lines: list[str] = []
        for bt in re.findall(r"\bBT\b(.*?)\bET\b", content, re.S):
            parts = [
                re.sub(r"\\([()\\])", r"\1", part)
                for part in re.findall(r"\(((?:\\.|[^\\()])*)\)", bt)
            ]
            if parts:
                lines.append("".join(parts))
        return "\n".join(lines)

    page_ids: list[int] = []
    for body in objects.values():
        if re.search(rb"/Type\s*/Pages\b", body):
            kids = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
            if kids:
                for ref in re.findall(rb"(\d+)\s+0\s+R", kids.group(1)):
                    kid_id = int(ref)
                    if re.search(rb"/Type\s*/Page\b", objects.get(kid_id, b"")):
                        page_ids.append(kid_id)
    if not page_ids:
        page_ids = [
            obj_id
            for obj_id in sorted(objects)
            if re.search(rb"/Type\s*/Page\b", objects[obj_id])
            and not re.search(rb"/Type\s*/Pages\b", objects[obj_id])
        ]

    pages: list[str] = []
    for page_id in page_ids:
        ref = re.search(rb"/Contents\s+(\d+)\s+0\s+R", objects[page_id])
        if ref:
            pages.append(stream_text(decode_stream(objects[int(ref.group(1))])))
    return pages


class TimesheetAttachmentTests(unittest.TestCase):
    def test_spec_uses_iso_week_for_single_week_and_range_for_multi_week(self):
        mapping = ni.build_mapping([
            {"name": "kettu-portal", "customer": "Kettu Logistics Oy", "nocfo_contact_id": 101, "nocfo_product_id": 7},
        ])
        week_drafts, _ = ni.build_drafts(
            {("kettu-portal", "2026-11-24"): 3.5}, mapping, "2026-11-23", "2026-11-29", invoicing_date="2026-11-29",
        )
        spec_week = nt.build_timesheet_spec(week_drafts[0])
        self.assertEqual(spec_week.filename, "timesheet-2026-W48-kettu-logistics-oy.pdf")
        self.assertEqual(spec_week.row_count, 1)
        self.assertEqual(spec_week.total_hours, 3.5)

        month_drafts, _ = ni.build_drafts(
            {("kettu-portal", "2026-11-05"): 2.0, ("kettu-portal", "2026-11-24"): 3.5},
            mapping, "2026-11-01", "2026-11-30", invoicing_date="2026-11-30",
        )
        spec_month = nt.build_timesheet_spec(month_drafts[0])
        self.assertEqual(spec_month.filename, "timesheet-2026-11-01_2026-11-30-kettu-logistics-oy.pdf")
        self.assertEqual(spec_month.row_count, 2)
        self.assertEqual(spec_month.total_hours, 5.5)

    def test_render_timesheet_pdf_bytes_produces_valid_pdf_and_escapes_html(self):
        mapping = ni.build_mapping([
            {"name": "alpha <beta> & co", "customer": "Nordic & Sons <Oy>", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "gamma-ops", "customer": "Nordic & Sons <Oy>", "nocfo_contact_id": 101, "nocfo_product_id": 7},
        ])
        drafts, _ = ni.build_drafts(
            {
                ("alpha <beta> & co", "2026-11-24"): 2.25,
                ("gamma-ops", "2026-11-25"): 1.5,
            },
            mapping, "2026-11-23", "2026-11-29", invoicing_date="2026-11-29",
        )
        pdf_bytes = nt.render_timesheet_pdf_bytes(drafts[0])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        pages = _extract_pdf_pages(pdf_bytes)
        self.assertEqual(len(pages), 1)
        text = pages[0]
        self.assertIn("Timesheet report", text)
        self.assertIn("Customer: Nordic & Sons <Oy>", text)
        self.assertIn("Period: 2026-11-23 to 2026-11-29", text)
        self.assertIn("Invoicing date: 2026-11-29", text)
        self.assertIn("Projects: alpha <beta> & co, gamma-ops", text)
        self.assertIn("Approved total: 3.75 hours (2 rows)", text)
        self.assertIn("Summary by project", text)
        self.assertIn("Daily breakdown", text)
        self.assertIn("2026-11-24\nalpha <beta> & co\n2.25 h", text)
        self.assertIn("2026-11-25\ngamma-ops\n1.50 h", text)
        self.assertIn("Total\n3.75 h", text)
        for entity in ("&lt;", "&gt;", "&amp;"):
            self.assertNotIn(entity, text)

    def test_render_timesheet_pdf_bytes_spans_multiple_pages_with_rows_and_totals(self):
        mapping = ni.build_mapping([
            {"name": "project-alpha", "customer": "Customer Alpha Oy", "nocfo_contact_id": 101, "nocfo_product_id": 7},
            {"name": "project-beta", "customer": "Customer Alpha Oy", "nocfo_contact_id": 101, "nocfo_product_id": 7},
        ])
        start = date(2026, 10, 1)
        hours = {}
        expected_days = []
        for idx in range(45):
            day_str = (start + timedelta(days=idx)).isoformat()
            expected_days.append(day_str)
            proj = "project-alpha" if idx % 2 == 0 else "project-beta"
            hours[(proj, day_str)] = 1.5
        drafts, _ = ni.build_drafts(
            hours, mapping, expected_days[0], expected_days[-1], invoicing_date="2026-11-15",
        )
        pdf_bytes = nt.render_timesheet_pdf_bytes(drafts[0])
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        pages = _extract_pdf_pages(pdf_bytes)
        self.assertGreater(len(pages), 1)
        self.assertIn("Customer: Customer Alpha Oy", pages[0])
        self.assertIn(f"Period: {expected_days[0]} to {expected_days[-1]}", pages[0])
        self.assertIn("Approved total: 67.50 hours (45 rows)", pages[0])
        self.assertIn("project-alpha\n34.50 h", pages[0])
        self.assertIn("project-beta\n33.00 h", pages[0])
        self.assertIn(f"{expected_days[0]}\nproject-alpha\n1.50 h", pages[0])
        self.assertNotIn(f"{expected_days[-1]}\nproject-alpha\n1.50 h", pages[0])
        self.assertIn(f"{expected_days[-1]}\nproject-alpha\n1.50 h", pages[-1])
        self.assertIn("Total\n67.50 h", pages[-1])

        full_text = "\n".join(pages)
        for idx, day_str in enumerate(expected_days):
            proj = "project-alpha" if idx % 2 == 0 else "project-beta"
            self.assertIn(f"{day_str}\n{proj}\n1.50 h", full_text)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.config = base / "timelog_projects.json"
        self.config.write_text(json.dumps({"projects": PROJECTS}), encoding="utf-8")
        self.cli_cfg_path = base / ".config" / "nocfo-cli" / "config.json"
        self.patches = [
            patch.object(rt, "reported_base_dir", return_value=base / "reported"),
            patch.object(ni, "oplog_path", return_value=base / "nocfo_oplog.jsonl"),
            patch.object(invoiced_time, "gittan_data_dir", return_value=base),
            patch.object(nocfo_client, "nocfo_cli_config_path", return_value=self.cli_cfg_path),
            # Keep a developer's real ~/.gittan/nocfo.json out of these tests.
            patch("core.nocfo_store.nocfo_store_path", return_value=base / ".gittan" / "nocfo.json"),
            patch.dict(os.environ, {"NOCFO_API_TOKEN": "t", "NOCFO_BUSINESS": "demo-oy"}),
            patch.object(cli_mod, "get_product", return_value=PRODUCT),
            patch.object(cli_mod, "get_contact", return_value=CONTACT),
            patch.object(cli_mod, "get_draft_invoice", return_value={"id": 900, "status": "DRAFT", "attachments": []}),
            patch.object(cli_mod, "upload_file", return_value={"id": 42, "name": "timesheet.pdf"}),
            patch.object(cli_mod, "attach_files_to_draft_invoice", return_value={"id": 900, "attachments": [42]}),
        ]
        for p in self.patches:
            p.start()
        rt.append_record(rt.ReportedTimeRecord(
            date="2026-11-20", project="Kettu Logistics", hours=3.5,
            source="manual", state="confirmed", note="synthetic",
        ))
        rt.append_record(rt.ReportedTimeRecord(
            date="2026-11-20", project="Saimaa Studio", hours=2.0,
            source="manual", state="proposed", note="not approved yet",
        ))

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _run(self, *extra, input=None):
        return CliRunner().invoke(app, [
            "nocfo-invoice", "--from", "2026-11-16", "--to", "2026-11-22",
            "--projects-config", str(self.config), *extra,
        ], input=input)

    def test_dry_run_prints_payload_and_never_calls_network(self):
        with patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run("--dry-run")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        create.assert_not_called()
        self.assertIn('"receiver": 101', result.output)
        self.assertIn('"product_count": 3.5', result.output)
        self.assertIn("<from NoCFO product 7>", result.output)
        self.assertIn("nothing was sent", result.output)
        self.assertIn("receiver is not checked", result.output)
        self.assertIn("Attachment: timesheet-2026-W47-kettu-logistics.pdf (PDF, 1 row, 3.50 h)", result.output)
        cli_mod.get_contact.assert_not_called()
        cli_mod.upload_file.assert_not_called()
        cli_mod.attach_files_to_draft_invoice.assert_not_called()
        # proposed (unapproved) time never reaches an invoice
        self.assertNotIn('"receiver": 202', result.output)

    def test_declining_confirmation_creates_nothing(self):
        with patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run(input="n\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        create.assert_not_called()
        self.assertIn("created=0, skipped=1", result.output)

    def test_confirmed_run_creates_draft_and_second_run_skips(self):
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 900, "status": "DRAFT"}) as create:
            first = self._run(input="y\n")
            second = self._run(input="y\n")
        self.assertEqual(first.exit_code, 0, msg=first.output)
        self.assertIn("draft invoice id=900", first.output)
        self.assertIn('"amount": 95.0', first.output)  # exact payload shown before the prompt
        self.assertEqual(create.call_count, 1)
        self.assertIn("already invoiced: NoCFO draft 900", second.output)
        statuses = [op.status for op in ni.load_ops()]
        self.assertEqual(statuses, ["pending", "created"])

    def test_unknown_outcome_stays_pending_and_blocks_repeat(self):
        with patch.object(cli_mod, "create_draft_invoice", side_effect=TimeoutError("read timed out")) as create:
            first = self._run(input="y\n")
            second = self._run(input="y\n")
        self.assertIn("unknown outcome", first.output)
        self.assertEqual(create.call_count, 1)
        self.assertIn("did not finish", second.output)

    def test_server_error_stays_pending_and_blocks_repeat(self):
        gateway = nocfo_client.NocfoHttpError("HTTP 502 bad gateway", 502)
        with patch.object(cli_mod, "create_draft_invoice", side_effect=gateway) as create:
            first = self._run(input="y\n")
            second = self._run(input="y\n")
        self.assertIn("unknown outcome", first.output)
        self.assertEqual(create.call_count, 1)
        self.assertIn("did not finish", second.output)

    def test_force_new_after_unknown_outcome_reuses_idempotency_key(self):
        with patch.object(cli_mod, "create_draft_invoice", side_effect=[TimeoutError("t"), {"id": 902}]) as create:
            self._run(input="y\n")
            retry = self._run("--force-new", input="y\n")
        self.assertIn("draft invoice id=902", retry.output)
        keys = [c.kwargs["idempotency_key"] for c in create.call_args_list]
        self.assertEqual(len(keys), 2)
        self.assertEqual(keys[0], keys[1])

    def test_rejected_force_new_does_not_hide_earlier_draft(self):
        rejected = nocfo_client.NocfoHttpError("HTTP 400", 400)
        with patch.object(cli_mod, "create_draft_invoice", side_effect=[{"id": 903}, rejected]) as create:
            self._run(input="y\n")
            self._run("--force-new", input="y\n")
            third = self._run(input="y\n")
        self.assertEqual(create.call_count, 2)
        self.assertIn("already invoiced: NoCFO draft 903", third.output)

    def test_rejected_force_new_does_not_settle_earlier_unknown_outcome(self):
        unauthorized = nocfo_client.NocfoHttpError("HTTP 401", 401)
        with patch.object(cli_mod, "create_draft_invoice",
                          side_effect=[TimeoutError("read timed out"), unauthorized]) as create:
            self._run(input="y\n")
            self._run("--force-new", input="y\n")
            third = self._run(input="y\n")
        self.assertEqual(create.call_count, 2)
        self.assertIn("did not finish", third.output)

    def test_force_new_retry_after_lost_response_reuses_its_own_key(self):
        with patch.object(cli_mod, "create_draft_invoice",
                          side_effect=[{"id": 905}, TimeoutError("read timed out"), {"id": 906}]) as create:
            self._run(input="y\n")
            self._run("--force-new", input="y\n")
            self._run("--force-new", input="y\n")
        keys = [c.kwargs["idempotency_key"] for c in create.call_args_list]
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(keys[1], keys[2])

    def test_successful_same_key_retry_settles_the_unknown_attempt(self):
        with patch.object(cli_mod, "create_draft_invoice",
                          side_effect=[TimeoutError("read timed out"), {"id": 907}, {"id": 908}]) as create:
            self._run(input="y\n")
            self._run("--force-new", input="y\n")
            normal = self._run(input="y\n")
            self._run("--force-new", input="y\n")
        self.assertIn("already invoiced: NoCFO draft 907", normal.output)
        keys = [c.kwargs["idempotency_key"] for c in create.call_args_list]
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[1], keys[2])

    def test_blocked_draft_does_not_read_its_product(self):
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 904}):
            self._run(input="y\n")
        with patch.object(cli_mod, "get_product", side_effect=RuntimeError("product deleted")) as get, \
                patch.object(cli_mod, "get_contact", side_effect=RuntimeError("contact deleted")) as contact:
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        get.assert_not_called()
        contact.assert_not_called()
        self.assertIn("already invoiced: NoCFO draft 904", result.output)

    def test_missing_address_is_listed_and_nothing_is_sent(self):
        incomplete = {"type": "PERSON", "invoicing_street": "", "invoicing_city": None, "invoicing_postal_code": "  "}
        with patch.object(cli_mod, "get_contact", return_value=incomplete), \
                patch.object(cli_mod, "create_draft_invoice") as create, \
                patch.object(cli_mod.typer, "confirm") as confirm:
            result = self._run()
        self.assertEqual(result.exit_code, 0, msg=result.output)
        create.assert_not_called()
        confirm.assert_not_called()
        for field in ("invoicing_street", "invoicing_city", "invoicing_postal_code"):
            self.assertIn(field, result.output)
        self.assertNotIn("contact_business_id", result.output)
        self.assertIn("Nothing was sent", result.output)

    def test_business_contact_without_business_id_is_named(self):
        contact = {
            "type": "BUSINESS",
            "invoicing_street": "Harbor 1", "invoicing_city": "Test City", "invoicing_postal_code": "00100",
            "contact_business_id": "", "invoicing_email": "",
        }
        with patch.object(cli_mod, "get_contact", return_value=contact), \
                patch.object(cli_mod, "create_draft_invoice") as create, \
                patch.object(cli_mod.typer, "confirm") as confirm:
            result = self._run()
        self.assertEqual(result.exit_code, 0, msg=result.output)
        create.assert_not_called()
        confirm.assert_not_called()
        self.assertIn("contact_business_id", result.output)
        self.assertIn("Nothing was sent", result.output)

    def test_complete_contact_is_asked_before_anything_is_sent(self):
        with patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run(input="n\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        create.assert_not_called()
        self.assertIn("Create this invoice as a DRAFT in NoCFO?", result.output)
        self.assertNotIn("is missing", result.output)

    def test_precondition_failure_lists_field_names(self):
        body = {"code": "invoice_preconditions_not_met", "field_errors": {
            "receiver.invoicing_street": ["This field is required."],
            "receiver.contact_business_id": ["This field is required."],
        }}
        rejected = nocfo_client.NocfoHttpError(f"HTTP 412 {json.dumps(body)}", 412, body=body)
        with patch.object(cli_mod, "create_draft_invoice", side_effect=rejected):
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertIn("receiver.invoicing_street", result.output)
        self.assertIn("receiver.contact_business_id", result.output)
        self.assertNotIn("invoice_preconditions_not_met", result.output)
        self.assertNotIn("This field is required", result.output)

    def test_definite_rejection_allows_retry(self):
        rejected = nocfo_client.NocfoHttpError("HTTP 400 bad row", 400)
        with patch.object(cli_mod, "create_draft_invoice", side_effect=[rejected, {"id": 901}]) as create:
            first = self._run(input="y\n")
            second = self._run(input="y\n")
        self.assertIn("rejected it", first.output)
        self.assertEqual(create.call_count, 2)
        self.assertIn("draft invoice id=901", second.output)

    def test_missing_credentials_fails_cleanly(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run(input="y\n")
        create.assert_not_called()
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("NOCFO_API_TOKEN", result.output)
        self.assertIn("NOCFO_BUSINESS", result.output)
        self.assertIn("nocfo auth configure", result.output)

    def test_cli_uses_nocfo_auth_token_when_env_token_unset_and_redacts_errors(self):
        stored_tok = "nocfo-cli-cli-test-secret-42"
        biz = "secret-cli-biz-42"
        self.cli_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        self.cli_cfg_path.write_text(json.dumps({"api_token": stored_tok}), encoding="utf-8")
        self.cli_cfg_path.chmod(0o600)

        with patch.dict(os.environ, {"NOCFO_BUSINESS": biz}, clear=True), \
                patch.object(cli_mod, "create_draft_invoice", return_value={"id": 930, "status": "DRAFT"}) as create:
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertEqual(create.call_count, 1)
        used_creds = create.call_args.args[0]
        self.assertEqual(used_creds.api_token, stored_tok)
        self.assertEqual(used_creds.business, biz)
        self.assertNotIn(stored_tok, result.output)
        self.assertNotIn(biz, result.output)

        # On a read failure with nocfo auth credentials, neither token nor business leaks.
        ni.oplog_path().unlink(missing_ok=True)
        invoiced_time.invoiced_path().unlink(missing_ok=True)
        err = nocfo_client.NocfoHttpError(
            f"GET /v1/invoicing/{biz}/product/7/ failed with Token {stored_tok}", 401,
        )
        with patch.dict(os.environ, {"NOCFO_BUSINESS": biz}, clear=True), \
                patch.object(cli_mod, "get_product", side_effect=err):
            failed = self._run(input="y\n")
        self.assertNotEqual(failed.exit_code, 0)
        self.assertNotIn(stored_tok, failed.output)
        self.assertNotIn(biz, failed.output)

    def test_damaged_oplog_stops_creation(self):
        ni.oplog_path().write_text("{not json\n", encoding="utf-8")
        with patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run(input="y\n")
        self.assertNotEqual(result.exit_code, 0)
        create.assert_not_called()
        self.assertIn("unreadable line", result.output)

    def test_unreadable_oplog_converts_os_and_unicode_errors(self):
        path = ni.oplog_path()
        path.write_bytes(b"\xff\xfe\x00")
        with self.assertRaises(ni.NocfoOplogError):
            ni.load_ops()

        path.write_text("", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_read(p, *args, **kwargs):
            if p == path:
                raise PermissionError("denied")
            return orig_read_text(p, *args, **kwargs)

        with patch.object(Path, "read_text", fail_read):
            with self.assertRaises(ni.NocfoOplogError):
                ni.load_ops()

    def test_draft_created_by_another_run_during_prompt_is_skipped(self):
        def other_run_logs_first(*_args, **_kwargs):
            ni.record_op(ni.NocfoOpRow(
                marker="gittan:101:2026-11-16:2026-11-22", business="demo-oy",
                invoice_id="1", contact_id=101, status="created", total_hours=3.5, payload_hash="x",
            ))
            return True

        with patch.object(cli_mod.typer, "confirm", side_effect=other_run_logs_first), \
                patch.object(cli_mod, "create_draft_invoice") as create:
            result = self._run()
        create.assert_not_called()
        self.assertIn("already created", result.output)

    def test_confirmed_run_uploads_and_links_timesheet_pdf(self):
        # POST replay returns stale empty attachments while live GET has [11] added in NoCFO.
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 910, "status": "DRAFT", "attachments": []}) as create, \
                patch.object(cli_mod, "upload_file", return_value={"id": 42, "name": "timesheet.pdf"}) as upload, \
                patch.object(cli_mod, "get_draft_invoice", return_value={"id": 910, "status": "DRAFT", "attachments": [11]}) as get_inv, \
                patch.object(cli_mod, "attach_files_to_draft_invoice", return_value={"id": 910, "attachments": [11, 42]}) as attach:
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertEqual(create.call_count, 1)
        upload.assert_called_once()
        self.assertTrue(upload.call_args.kwargs["content"].startswith(b"%PDF-"))
        self.assertEqual(upload.call_args.kwargs["filename"], "timesheet-2026-W47-kettu-logistics.pdf")
        self.assertTrue(upload.call_args.kwargs["idempotency_key"].endswith(":timesheet"))
        get_inv.assert_called_once()
        self.assertEqual(get_inv.call_args.args[1], "910")
        attach.assert_called_once()
        self.assertEqual(attach.call_args.args[1], "910")
        self.assertEqual(attach.call_args.args[2], [11, 42])
        self.assertIn("Attached timesheet PDF timesheet-2026-W47-kettu-logistics.pdf (file id=42) to draft 910", result.output)

    def test_force_new_replay_preserves_newer_live_attachments_added_in_nocfo(self):
        # First attempt times out; user attaches [501, 502] manually in NoCFO before --force-new.
        # NoCFO replays the original POST response (attachments: []), so live GET must win.
        replayed_post = {"id": 914, "status": "DRAFT", "attachments": []}
        live_draft = {"id": 914, "status": "DRAFT", "attachments": [501, 502]}
        with patch.object(cli_mod, "create_draft_invoice", side_effect=[TimeoutError("timeout"), replayed_post]), \
                patch.object(cli_mod, "upload_file", return_value={"id": 42}), \
                patch.object(cli_mod, "get_draft_invoice", return_value=live_draft) as get_inv, \
                patch.object(cli_mod, "attach_files_to_draft_invoice", return_value={"id": 914, "attachments": [501, 502, 42]}) as attach:
            self._run(input="y\n")
            retry = self._run("--force-new", input="y\n")
        self.assertEqual(retry.exit_code, 0, msg=retry.output)
        get_inv.assert_called_once()
        attach.assert_called_once()
        self.assertEqual(attach.call_args.args[2], [501, 502, 42])
        self.assertIn("Attached timesheet PDF", retry.output)

    def test_live_get_already_containing_file_skips_redundant_patch(self):
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 915, "status": "DRAFT", "attachments": []}), \
                patch.object(cli_mod, "upload_file", return_value={"id": 42}), \
                patch.object(cli_mod, "get_draft_invoice", return_value={"id": 915, "status": "DRAFT", "attachments": [501, 42]}), \
                patch.object(cli_mod, "attach_files_to_draft_invoice") as attach:
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        attach.assert_not_called()
        self.assertIn("Attached timesheet PDF", result.output)

    def test_live_get_failure_or_unexpected_shape_fails_closed_without_patch(self):
        secret_tok = "tok-secret-get-fail-999"
        secret_biz = "biz-secret-get-fail-888"
        bad_get_cases = (
            nocfo_client.NocfoHttpError(f"GET /v1/invoicing/{secret_biz}/invoice/916/ failed with {secret_tok}", 502),
            {"id": 916, "status": "DRAFT"},  # missing attachments key
            {"id": 916, "status": "DRAFT", "attachments": "unexpected"},  # non-list
            {"id": 916, "status": "DRAFT", "attachments": [True]},  # bool element
            {"id": 916, "status": "ACCEPTED", "attachments": [501]},  # no longer DRAFT
        )
        for idx, case in enumerate(bad_get_cases):
            ni.oplog_path().unlink(missing_ok=True)
            invoiced_time.invoiced_path().unlink(missing_ok=True)
            get_kwargs = {"side_effect": case} if isinstance(case, Exception) else {"return_value": case}
            with patch.dict(os.environ, {"NOCFO_API_TOKEN": secret_tok, "NOCFO_BUSINESS": secret_biz}), \
                    patch.object(cli_mod, "create_draft_invoice", return_value={"id": 916 + idx, "status": "DRAFT"}), \
                    patch.object(cli_mod, "upload_file", return_value={"id": 78}), \
                    patch.object(cli_mod, "get_draft_invoice", **get_kwargs), \
                    patch.object(cli_mod, "attach_files_to_draft_invoice") as attach:
                result = self._run(input="y\n")
            self.assertEqual(result.exit_code, 0, msg=result.output)
            attach.assert_not_called()
            self.assertIn(f"draft invoice {916 + idx} was created", result.output)
            self.assertIn("file id=78", result.output)
            self.assertIn("Skipped PATCH", result.output)
            self.assertNotIn(secret_tok, result.output)
            self.assertNotIn(secret_biz, result.output)

    def test_patch_response_missing_merged_attachment_ids_warns_partial_success(self):
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 925, "status": "DRAFT"}), \
                patch.object(cli_mod, "upload_file", return_value={"id": 42}), \
                patch.object(cli_mod, "get_draft_invoice", return_value={"id": 925, "status": "DRAFT", "attachments": [501]}), \
                patch.object(cli_mod, "attach_files_to_draft_invoice", return_value={"id": 925, "attachments": [42]}):
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertIn("draft invoice 925 was created", result.output)
        self.assertIn("missing expected attachment id(s): 501", result.output)
        self.assertIn("attachment_failed=1", result.output)

    def test_no_attach_timesheet_flag_skips_upload_and_link(self):
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 911, "status": "DRAFT"}), \
                patch.object(cli_mod, "upload_file") as upload, \
                patch.object(cli_mod, "attach_files_to_draft_invoice") as attach:
            result = self._run("--no-attach-timesheet", input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        upload.assert_not_called()
        attach.assert_not_called()
        self.assertIn("draft invoice id=911", result.output)

    def test_upload_failure_warns_with_draft_id_and_never_retries_draft(self):
        upload_err = nocfo_client.NocfoHttpError("NoCFO POST /v1/business/{business}/file_upload/ failed: HTTP 500", 500)
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 912, "status": "DRAFT"}) as create, \
                patch.object(cli_mod, "upload_file", side_effect=upload_err), \
                patch.object(cli_mod, "attach_files_to_draft_invoice") as attach:
            first = self._run(input="y\n")
            second = self._run(input="y\n")
        self.assertEqual(first.exit_code, 0, msg=first.output)
        self.assertEqual(create.call_count, 1)
        attach.assert_not_called()
        self.assertIn("draft invoice 912 was created", first.output)
        self.assertIn("do not re-create the draft", first.output)
        self.assertIn("attachment_failed=1", first.output)
        # Second run sees the created draft in the op-log and skips it (no duplicate).
        self.assertIn("already invoiced: NoCFO draft 912", second.output)

    def test_link_failure_names_draft_id_and_uploaded_file_id_without_retry(self):
        link_err = nocfo_client.NocfoHttpError("NoCFO PATCH /v1/invoicing/{business}/invoice/913/ failed: HTTP 423", 423)
        with patch.object(cli_mod, "create_draft_invoice", return_value={"id": 913, "status": "DRAFT"}) as create, \
                patch.object(cli_mod, "upload_file", return_value={"id": 77}), \
                patch.object(cli_mod, "attach_files_to_draft_invoice", side_effect=link_err):
            result = self._run(input="y\n")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertEqual(create.call_count, 1)
        self.assertIn("draft invoice 913 was created", result.output)
        self.assertIn("file id=77", result.output)
        self.assertIn("attach file 77 manually", result.output)


class ProfileNormalizationTests(unittest.TestCase):
    def test_normalize_profile_keeps_nocfo_ids(self):
        from core.config import normalize_profile

        profile = normalize_profile({"name": "Kettu", "nocfo_contact_id": "101", "nocfo_product_id": 7})
        self.assertEqual((profile["nocfo_contact_id"], profile["nocfo_product_id"]), (101, 7))

    def test_normalize_profile_rejects_bad_nocfo_id(self):
        from core.config import normalize_profile

        with self.assertRaises(ValueError):
            normalize_profile({"name": "Kettu", "nocfo_contact_id": True})


class OplogQueryTests(unittest.TestCase):
    def test_parse_marker_and_created_draft_ops_filter_overlap_and_dedupe(self):
        self.assertEqual(
            ni.parse_marker("gittan:101:2026-11-23:2026-11-29"),
            (101, "2026-11-23", "2026-11-29"),
        )
        self.assertIsNone(ni.parse_marker("gittan:101:2026-02-30:2026-03-01"))
        self.assertIsNone(ni.parse_marker("other:101:2026-11-23:2026-11-29"))

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            rows = [
                ni.NocfoOpRow("gittan:101:2026-11-16:2026-11-22", "demo-oy", "800", 101, "created", 2.0, "h0"),
                ni.NocfoOpRow("gittan:101:2026-11-23:2026-11-29", "demo-oy", "", 101, "pending", 3.5, "h1"),
                ni.NocfoOpRow("gittan:101:2026-11-23:2026-11-29", "demo-oy", "900", 101, "created", 3.5, "h1"),
                ni.NocfoOpRow("gittan:101:2026-11-01:2026-11-30", "demo-oy", "901", 101, "created", 10.0, "h2"),
                ni.NocfoOpRow("gittan:101:2026-11-23:2026-11-29", "demo-oy", "900", 101, "created", 3.5, "h1"),
                ni.NocfoOpRow("gittan:202:2026-11-23:2026-11-29", "other-oy", "999", 202, "created", 1.0, "h3"),
            ]
            for row in rows:
                ni.record_op(row, data_dir=data_dir)

            week = ni.created_draft_ops(
                "demo-oy", data_dir=data_dir, date_from="2026-11-23", date_to="2026-11-29"
            )
            self.assertEqual([r.invoice_id for r in week], ["900", "901"])
            all_ops = ni.created_draft_ops("demo-oy", data_dir=data_dir)
            self.assertEqual([r.invoice_id for r in all_ops], ["900", "901", "800"])


if __name__ == "__main__":
    unittest.main()
