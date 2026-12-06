# Backlog: NoCFO draft invoices from approved hours (`gittan nocfo-invoice`)

First accounting push target. Gittan proposes hours, the user approves them,
and NoCFO (a Finnish accounting service) receives a **draft** sales invoice
that a human accepts and sends inside NoCFO. Gittan stays out of accounting:
no VAT, no prices, no invoice numbers, no sending.

Product model: [`simple-invoicing-model.md`](../ideas/simple-invoicing-model.md)
(*push-only, dry-run prints the exact payload, explicit confirm, idempotency,
draft-first*). Partner shape: [`partner-briefs/nocfo.md`](../ideas/partner-briefs/nocfo.md).

## Decisions

- **D1 — Input is approved time only.** Rows come from confirmed/edited
  `reported_time` (`gittan reported review` / `reported add`), never from raw
  observed sessions. `Uncategorized` is never invoiced.
- **D2 — Mapping.** Each profile in `timelog_projects.json` may set
  `nocfo_contact_id` (the invoice receiver) and `nocfo_product_id` (an hourly
  product in NoCFO that carries price, unit and VAT). A project needs both, or
  its hours are listed as "not invoiced".
- **D3 — Granularity.** One draft per NoCFO contact per period; one row per
  project + day, so the customer sees the hour basis the user approved.
- **D4 — Auth.** The user's own NoCFO personal API token (`NOCFO_API_TOKEN`)
  and business slug (`NOCFO_BUSINESS`), the same variables NoCFO's own
  `nocfo-cli` reads. Token and base URL fall back **independently** to
  `nocfo-cli`'s local auth store (`~/.config/nocfo-cli/config.json`, written
  with `0600` permissions by `nocfo auth configure`):
  - Token: `--nocfo-api-token` > `NOCFO_API_TOKEN` > `api_token` in
    `~/.config/nocfo-cli/config.json`.
  - Base URL: explicit base URL > `NOCFO_BASE_URL` > optional HTTPS `base_url`
    in `~/.config/nocfo-cli/config.json` > default production URL (so a stored
    HTTPS `base_url` may still be used when `NOCFO_BASE_URL` is unset, even if
    `NOCFO_API_TOKEN` is set in the environment).
  - Business slug: `--nocfo-business` > `NOCFO_BUSINESS`. `nocfo-cli` (verified
    v1.10.0) does not store a default business slug, so `NOCFO_BUSINESS` (or
    `--nocfo-business`) is still required.
  Gittan reads the file strictly read-only and fails closed on missing,
  symlinked, non-regular, wrong-owner, overly permissive (`mode & 0o077 != 0`),
  oversized, or corrupt files. Gittan never writes or stores the token. Partner
  OAuth is `do not build yet`.
- **D5 — Idempotency.** Local op-log (`<gittan data dir>/nocfo_oplog.jsonl`)
  keyed by contact + period. A `pending` row is written before each POST and
  `created` / `rejected` after it. `created` and `pending` (unknown outcome:
  timeout, 5xx, 408, 409) block a repeat until `--force-new`; only a refusing
  4xx allows a retry. Each POST also carries NoCFO's `Idempotency-Key`; a
  `--force-new` retry of an unfinished attempt with the same body reuses its
  key, so NoCFO replays the first draft (within 24 h) instead of creating another.
- **D6 — Draft only.** The client has a create call and a read call. No accept,
  send, paid or delete call exists in Gittan, and a payload that sets `status`
  is refused.

---

### NoCFO draft invoice MVP — `gittan nocfo-invoice`

- priority: **now**
- acceptance:
  - `--dry-run` previews the draft rows per contact and makes no network call.
  - A real run prints the exact payload (with product price and VAT) before asking.
  - Without `--dry-run`, each draft needs an interactive yes (default No).
  - Created drafts are logged locally; a re-run for the same contact and period
    is skipped with the earlier draft id.
  - Missing credentials fail with the env var names, before any network call.

```gherkin
Feature: NoCFO draft invoice from approved hours
  Scenario: Dry run shows the payload without calling NoCFO
    Given confirmed reported time for a project mapped to a NoCFO contact and product
    When I run "gittan nocfo-invoice --from 2026-11-16 --to 2026-11-22 --dry-run"
    Then I see one draft per contact with one row per project and day
    And nothing is sent to NoCFO

  Scenario: Unapproved time is never invoiced
    Given proposed (not confirmed) reported time for a mapped project
    When I run the command for that period
    Then that time does not appear in any draft

  Scenario: Confirmed run creates a draft once
    Given I answer yes to "Create this invoice as a DRAFT in NoCFO?"
    When the command runs twice for the same period
    Then exactly one draft is created and the second run reports it was skipped
```

### Verify against a live account

- priority: **next** (blocks a real customer invoice)
- Row and invoice fields follow NoCFO's published OpenAPI schema
  (`InvoiceRequest`: `receiver`, `invoicing_date`, `payment_condition_days`;
  `InvoiceRowRequest`: `name`, `unit`, `amount` = unit price, `vat_rate`,
  `vat_code`, `product_count` = quantity, optional `product`, `description`).
  Name, unit, VAT-exclusive price and VAT are copied from the NoCFO product
  read just before the draft; Gittan only supplies `product_count`.
- First live run done 2026-12-06: one draft created for a test contact, with
  rows copied from the product and hours as `product_count`. The test product
  has 0 % VAT, so whether the row `amount` is read as VAT-exclusive is still
  unchecked; repeat with a VAT-bearing product before a real customer invoice.

### Check the receiver before the POST

- priority: **next** (found on the first live run)
- NoCFO rejects a draft with HTTP 412 `invoice_preconditions_not_met` when the
  receiver contact lacks invoicing details. Seen on the live run, one field set at
  a time: `invoicing_street`, `invoicing_city`, `invoicing_postal_code`, and for a
  `BUSINESS` contact `contact_business_id`. The response lists them in
  `field_errors` (`receiver.<field>`), so today the operator fixes one, reruns,
  and meets the next.
- Before asking "Create this invoice as a DRAFT?", read the receiver contact
  (`GET /v1/business/{business}/contacts/{id}/`; the run already reads the
  product) and list every missing field at once, with the contact in NoCFO as
  the place to fix them. `--dry-run` stays offline and only notes that the
  receiver is not checked.
- On a 412 anyway (NoCFO's rule set may be wider), print the `field_errors`
  keys as a list instead of the raw body.
- Built in the receiver-precheck change: the check runs before the confirm,
  and a 412 prints those keys.
- An email address is not required for a draft; do not ask for one.

```gherkin
Feature: Receiver precheck for NoCFO drafts

  Scenario: Missing invoicing details are listed before anything is sent
    Given a mapped project whose NoCFO contact has no street, city or postal code
    When I run the command without --dry-run
    Then I see all three missing fields in one message
    And I am not asked to create the draft
    And no invoice request is sent

  Scenario: A business contact also needs its business id
    Given a BUSINESS contact with a full address and no business id
    When I run the command without --dry-run
    Then the message names the missing business id

  Scenario: A complete contact goes straight to the confirmation
    Given a contact with all invoicing details
    When I run the command without --dry-run
    Then I am asked "Create this invoice as a DRAFT in NoCFO?"
```

### Attach timesheet PDF to each draft

- Verified against NoCFO's production OpenAPI spec (`https://api-prd.nocfo.io/openapi`):
  1. Upload the generated timesheet PDF via `POST /v1/business/{business}/file_upload/` (`multipart/form-data`, `Idempotency-Key` supported, returns `AttachmentInstance.id`).
  2. Read the draft's live state immediately before linking via `GET /v1/invoicing/{business}/invoice/{invoice_id}/` (`Invoice.attachments`, `Invoice.status`). NoCFO's OpenAPI spec exposes no `ETag` / `If-Match` conditional-update header or append-only attachment endpoint, so reading live state right before `PATCH` prevents an idempotent `POST` replay from overwriting attachments added in NoCFO since creation (and fails closed if `GET` fails, `status != DRAFT`, or `attachments` has an unexpected shape).
  3. Link the deduplicated list (`[*live_ids, file_id]`) via `PATCH /v1/invoicing/{business}/invoice/{invoice_id}/` with `{"attachments": [...]}` (`PatchedInvoiceRequest.attachments`; draft-only, returns HTTP 423 if locked) and verify every merged ID is present in the `PATCH` response.
- Draft creation always runs first and writes `created` to `nocfo_oplog.jsonl` immediately. If PDF generation, upload, live `GET`, or `PATCH` fails afterward, draft creation is never retried; Gittan surfaces a partial-success warning naming the created draft id (and uploaded file id when available).
- Opt out with `--no-attach-timesheet` (CLI) or `attachTimesheet: false` (`/__gittan/nocfo-invoice`).

### Doctor health check (`gittan doctor --nocfo`)

- Strictly read-only diagnostic rows in `gittan doctor` (`core/doctor_nocfo_row.py`), controlled by `--nocfo auto|on|off` (default `auto`) and `--offline`:
  - **Unconfigured (`auto`)**: when neither NoCFO env vars nor NoCFO project mappings are present, reports `Not configured (auto)` with zero network calls.
  - **Credentials & format**: checks `NOCFO_API_TOKEN`, `NOCFO_BUSINESS`, and optional `NOCFO_BASE_URL` presence and syntax (rejects `http://`, embedded URL userinfo, whitespace/`Token ` prefix in token, or URL/slash in business slug). Every output string and structured dict is scrubbed with `redact_credentials()`.
  - **Live API & business readiness**: `GET /v1/business/{business_slug}/` (`settings.business.retrieve`) checks authentication (401/403/404/unreachable) and OpenAPI `Business` flags (`can_invoice`, `has_business_address`, `billing_lock_reason`, `einvoicing_enabled`, `country`).
  - **Mappings & products**: validates `nocfo_contact_id` / `nocfo_product_id` in `timelog_projects.json` (catching partial mappings, invalid IDs, and mistyped `nocfo_customer_id`/`product_id`) and reads each mapped product via `GET /v1/invoicing/{business_slug}/product/{product_id}/` (`invoicing_product_retrieve`) to verify `name`, `unit`, `vat_exclusive_amount`/`amount`, `vat_rate`, and `vat_code`.
  - **Recipient invoice readiness (HTTP 412 precheck)**: reads each mapped contact via `GET /v1/business/{business_slug}/contacts/{contact_id}/` (`invoicing_contact_retrieve`), checking `missing_receiver_fields()` (`invoicing_street`, `invoicing_city`, `invoicing_postal_code`, and `contact_business_id` for `BUSINESS`) plus NoCFO's OpenAPI readiness flags (`is_invoicing_enabled`, `can_be_invoiced`, `can_be_invoiced_via_einvoice`, `can_be_invoiced_via_email`).

### Later

- Read back draft status (accepted / sent / paid) for the effective hourly rate.
- Partner OAuth instead of a personal token — `do not build yet`.

## Traceability

A first live draft was created on 2026-12-06. The receiver precheck is built.
Whether a VAT-bearing product's row `amount` is VAT-exclusive is still
unchecked, hence `conditional GO`.

- story_id: GH-585
- spec_status: draft
- implementation_status: built
- created_at: 2026-11-26
- last_updated_at: 2026-12-06
- implementation.pr: #585
- implementation.branch: task/nocfo-draft-invoice
- implementation.commits: []
- validation.evidence: tests/test_nocfo_invoice.py (synthetic data, all network calls mocked); one live draft on a test contact (2026-12-06)
- validation.decision: conditional GO
- covers: nocfo-invoice
- related:
  - `core/nocfo_client.py`, `core/nocfo_invoice.py`, `core/cli_nocfo_invoice.py`, `core/doctor_nocfo_row.py`
  - mirrors `gittan toggl-sync` ([`toggl-posting-task.md`](toggl-posting-task.md))
  - API source: NoCFO's MIT `nocfo-cli` toolkit on PyPI (v1.10.0)
- changelog:
  - 2026-11-26: Initial spec and MVP built (PR #585).
  - 2026-11-26: Review fixes — op-log fails closed on a damaged line; re-check
    before each POST; NoCFO ids kept by `normalize_profile`.
  - 2026-11-26: Rows follow NoCFO's OpenAPI schema (hours in `product_count`,
    price/unit/VAT copied from the product); `payment_condition_days` added;
    op-log writes `pending` before each POST so an unknown outcome blocks a repeat.
  - 2026-11-26: 5xx/408/409 count as unknown outcomes; `Idempotency-Key` header
    added (NoCFO developer docs, using-the-api/idempotency).
  - 2026-11-26: Each `pending` attempt is settled only by its own outcome row, so
    a rejected `--force-new` retry never unblocks an earlier unknown outcome.
  - 2026-11-26: An unsettled attempt is reported before an earlier created
    draft, so a `--force-new` retry after a lost response reuses its own key.
  - 2026-11-26: A `created` row settles every attempt that sent its key, so a
    successful same-body retry clears the earlier unknown outcome.
  - 2026-12-06: First live draft on a test contact. Added "Check the receiver
    before the POST" after NoCFO answered 412 for missing receiver invoicing
    details, and a later item to reuse the NoCFO CLI's stored token.
  - 2026-12-06: Receiver precheck built. A real run lists every missing
    invoicing field before asking; a 412 prints `field_errors` keys.
  - 2026-12-06: Verified NoCFO OpenAPI file upload (`POST /v1/business/{business}/file_upload/`)
    and draft attachment linking (`PATCH /v1/invoicing/{business}/invoice/{id}/` with
    `attachments`); wired timesheet PDF generation and partial-success handling into CLI
    and `/__gittan/nocfo-invoice`.
  - 2026-12-06: Added safe read-only fallback to `nocfo-cli`'s local auth store
    (`~/.config/nocfo-cli/config.json`) with independent resolution for token
    (`api_token` when `--nocfo-api-token` / `NOCFO_API_TOKEN` are unset) and
    optional HTTPS `base_url` (when `NOCFO_BASE_URL` is unset, even if the
    token came from env); explicit CLI flags and env vars always take
    precedence, and `NOCFO_BUSINESS` remains required (`nocfo-cli` v1.10.0 does
    not store a business slug).
  - 2026-12-06: Added read-only NoCFO health check to `gittan doctor` (`--nocfo auto|on|off`,
    `--offline`) covering credential format/redaction, business access, mapped product VAT/price
    fields, and contact invoice readiness (`can_be_invoiced` + missing address / HTTP 412 risk).
