"""Bridge operation for `/__gittan/nocfo-invoice` (preview and DRAFT creation).

Safety invariants:
- NoCFO credentials are read only from the bridge process environment
  (``NOCFO_API_TOKEN``, ``NOCFO_BUSINESS``, optional ``NOCFO_BASE_URL``) with
  independent read-only fallback to ``nocfo-cli``'s local auth store
  (``~/.config/nocfo-cli/config.json``) for ``api_token`` (when
  ``NOCFO_API_TOKEN`` is unset) and optional HTTPS ``base_url`` (when
  ``NOCFO_BASE_URL`` is unset) — never accepted in a request body and never
  included in any response.
- Invoice creation is strictly DRAFT-only (via
  ``core.nocfo_client.create_draft_invoice``), with receiver field precheck and
  local op-log idempotency matching ``core/cli_nocfo_invoice.py``.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.block_edits import invoice_texts
from core.bridge_reported import BadRequest, parse_bool, parse_day, parse_text
from core.config import load_projects_config_payload
from core.customer_files import billing_layer
from core.invoiced_time import (
    InvoicedTimeError,
    customer_of,
    invoiced_hours,
    refs_by_project_day,
    still_to_invoice,
    where_invoiced,
)
from core.nocfo_client import (
    NocfoHttpError,
    attach_files_to_draft_invoice,
    create_draft_invoice,
    get_contact,
    get_draft_invoice,
    get_product,
    inspect_nocfo_credentials,
    missing_credentials_message,
    redact_credentials,
    upload_file,
)
from core.nocfo_invoice import (
    DEFAULT_PAYMENT_DAYS,
    DraftInvoice,
    NocfoOplogError,
    NocfoOpRow,
    blocking_markers,
    blocking_op,
    build_drafts,
    build_mapping,
    missing_receiver_fields,
    missing_receiver_message,
    oplog_lock,
    payload_hash,
    placeholder_products,
    record_invoiced_draft,
    record_op,
    skip_reason,
)
from core.nocfo_timesheet import attach_timesheet_to_draft, build_timesheet_spec
from core.reported_time import load_records, reported_hours_by_project_day

_FORBIDDEN_NOCFO_KEYS = frozenset({
    "nocfoApiToken",
    "nocfo_api_token",
    "apiToken",
    "api_token",
    "token",
    "nocfoBusiness",
    "nocfo_business",
    "status",
    "accept",
    "send",
})


@dataclass(frozen=True)
class NocfoBridgeRequest:
    date_from: str
    date_to: str
    dry_run: bool
    project: Optional[str]
    payment_days: int
    force_new: bool
    check_receiver: bool
    attach_timesheet: bool = True
    # businessKey from the preview: create refuses if the business changed since.
    expect_business_key: Optional[str] = None
    # Only drafts that bill these projects (one customer's page in hive). None = everything approved.
    projects: Optional[Tuple[str, ...]] = None


_MAX_PROJECTS = 200


def business_key(business: Optional[str]) -> Optional[str]:
    """Short, non-reversible tag of the NoCFO business, safe to hand to hive."""
    if not business:
        return None
    return hashlib.sha256(business.encode("utf-8")).hexdigest()[:12]


def parse_nocfo_request(body: dict) -> NocfoBridgeRequest:
    forbidden = sorted(k for k in body if k in _FORBIDDEN_NOCFO_KEYS)
    if forbidden:
        raise BadRequest(
            f"unsupported field(s): {', '.join(forbidden)}. "
            "NoCFO credentials come from the server environment or local nocfo auth config and drafts are never accepted or sent here."
        )
    start = parse_day(body.get("from"), "from")
    end = parse_day(body.get("to"), "to")
    if start > end:
        raise BadRequest("from must be on or before to")
    dry_run = parse_bool(body, "dryRun", True)
    force_new = parse_bool(body, "forceNew", False)
    check_receiver = parse_bool(body, "checkReceiver", False)
    attach_timesheet = parse_bool(body, "attachTimesheet", True)
    raw_project = body.get("project")
    project = parse_text(raw_project, "project") if raw_project is not None else None
    raw_projects = body.get("projects")
    projects: Optional[Tuple[str, ...]] = None
    if raw_projects is not None:
        if project is not None:
            # `project` drops rows from a draft; the marker would then hide the contact's other hours.
            raise BadRequest("give project or projects, not both")
        if not isinstance(raw_projects, list) or not 1 <= len(raw_projects) <= _MAX_PROJECTS:
            raise BadRequest(f"projects must be a list of 1-{_MAX_PROJECTS} names")
        projects = tuple(parse_text(name, "projects") for name in raw_projects)
    raw_key = body.get("expectBusinessKey")
    expect_key = parse_text(raw_key, "expectBusinessKey") if raw_key is not None else None
    if expect_key is not None and len(expect_key) > 64:
        raise BadRequest("expectBusinessKey is too long")
    raw_days = body.get("paymentDays")
    if raw_days is None:
        payment_days = DEFAULT_PAYMENT_DAYS
    elif isinstance(raw_days, bool) or not isinstance(raw_days, int) or not 0 <= raw_days <= 365:
        raise BadRequest("paymentDays must be a whole number between 0 and 365")
    else:
        payment_days = raw_days
    return NocfoBridgeRequest(
        date_from=start,
        date_to=end,
        dry_run=dry_run,
        project=project,
        payment_days=payment_days,
        force_new=force_new,
        check_receiver=check_receiver,
        attach_timesheet=attach_timesheet,
        expect_business_key=expect_key,
        projects=projects,
    )


def _http_error_context(exc: NocfoHttpError) -> str:
    keys = exc.field_error_keys()
    if keys:
        return f"HTTP {exc.status}: {', '.join(keys)}"
    return f"HTTP {exc.status}"


def _rejection_message(exc: NocfoHttpError) -> str:
    keys = exc.field_error_keys()
    if keys:
        return f"Failed (NoCFO rejected it, HTTP {exc.status}, nothing created): {', '.join(keys)}"
    return f"Failed (NoCFO rejected it, HTTP {exc.status}, nothing created)."


def _empty_summary() -> Dict[str, int]:
    return {
        "created": 0,
        "skipped": 0,
        "blocked": 0,
        "failed": 0,
        "previewed": 0,
        "attached": 0,
        "attachmentFailed": 0,
    }


def _error_response(
    *,
    code: str,
    output: str,
    dry_run: bool,
    nocfo_configured: bool,
    missing_env: List[str],
    unmapped: Dict[str, float],
    http_status: Optional[int] = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "code": code,
        "nocfoConfigured": nocfo_configured,
        "missingEnv": missing_env,
        "drafts": [],
        "unmapped": unmapped,
        "summary": _empty_summary(),
    }
    if http_status is not None:
        data["httpStatus"] = http_status
    return {"ok": False, "dryRun": dry_run, "data": data, "output": output}


def _only_projects(
    drafts: List[DraftInvoice], unmapped: Dict[str, float], projects: Optional[Tuple[str, ...]]
) -> Tuple[List[DraftInvoice], Dict[str, float]]:
    """Keep the drafts that bill one of ``projects``.

    Always whole drafts: a draft is claimed per contact and period, so one that left
    out the contact's other projects would stop their hours from being invoiced.
    """
    if projects is None:
        return drafts, unmapped
    wanted = set(projects)
    return (
        [d for d in drafts if any(row.project in wanted for row, _ in d.rows)],
        {name: hours for name, hours in unmapped.items() if name in wanted},
    )


def _draft_base_dict(draft: DraftInvoice, contact_name: Optional[str] = None) -> Dict[str, Any]:
    return {
        "contactId": draft.contact_id,
        "contactName": contact_name or draft.customer_name or None,
        "dateFrom": draft.date_from,
        "dateTo": draft.date_to,
        "totalHours": draft.total_hours,
        "marker": draft.marker,
        "rows": [
            {"day": r.day, "project": r.project, "hours": r.hours, **({"text": r.text} if r.text else {})}
            for r, _ in draft.rows
        ],
    }


def _draft_header_line(draft: DraftInvoice) -> str:
    return (
        f"Draft for NoCFO contact {draft.contact_id}: {len(draft.rows)} row(s), "
        f"{draft.total_hours:.2f} h ({draft.date_from} – {draft.date_to})"
    )


def run_nocfo_invoice(
    req: NocfoBridgeRequest,
    projects_config: Path,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Preview (`dry_run=True`) or create (`dry_run=False`) NoCFO DRAFT invoices."""
    from core.nocfo_store import nocfo_store_path

    # Same store the nocfo-credentials route writes, also when serve has a data_dir.
    cred_status = inspect_nocfo_credentials(gittan_store_path=nocfo_store_path(data_dir))
    creds = cred_status.credentials
    missing_env = list(cred_status.missing)
    nocfo_configured = creds is not None

    try:
        config_payload = load_projects_config_payload(projects_config)
    except (OSError, ValueError) as exc:
        return _error_response(
            code="config_error",
            output=f"Could not read projects config: {exc}",
            dry_run=req.dry_run,
            nocfo_configured=nocfo_configured,
            missing_env=missing_env,
            unmapped={},
        )

    mapping = build_mapping(config_payload.get("projects", []))
    records = load_records(data_dir=data_dir)
    approved = reported_hours_by_project_day(data_dir=data_dir, records=records)
    try:
        # Asked for again on purpose: then the hours count from the start.
        already = {} if req.force_new else invoiced_hours(data_dir)
    except InvoicedTimeError as exc:
        return _error_response(
            code="invoiced_error",
            output=str(exc),
            dry_run=req.dry_run,
            nocfo_configured=nocfo_configured,
            missing_env=missing_env,
            unmapped={},
        )
    drafts, unmapped = build_drafts(
        still_to_invoice(approved, already),
        mapping,
        req.date_from,
        req.date_to,
        project_filter=req.project,
        texts=invoice_texts(data_dir, records=records),
        refs=refs_by_project_day(records),
    )
    drafts, unmapped = _only_projects(drafts, unmapped, req.projects)

    lines: List[str] = [
        f"Not invoiced (no nocfo_contact_id/nocfo_product_id): {name} {hours:.2f} h"
        for name, hours in sorted(unmapped.items())
    ]

    if not drafts:
        wanted = [req.project] if req.project is not None else req.projects
        billed = where_invoiced(req.date_from, req.date_to, wanted, data_dir) if already else []
        lines.append(
            f"Every approved hour in this period is already invoiced: {', '.join(billed)}."
            if billed else "No approved hours to invoice in this period."
        )
        return {
            "ok": True,
            "dryRun": req.dry_run,
            "data": {
                "code": "already_invoiced" if billed else "no_approved_hours",
                "nocfoConfigured": nocfo_configured,
                "missingEnv": missing_env,
                "drafts": [],
                "unmapped": unmapped,
                "summary": _empty_summary(),
            },
            "output": "\n".join(lines),
        }

    if req.dry_run:
        return _run_nocfo_dry_run(req, drafts, unmapped, lines, creds, nocfo_configured, missing_env, data_dir)

    if creds is None:
        lines.append(missing_credentials_message(cred_status))
        return _error_response(
            code="missing_credentials",
            output="\n".join(lines),
            dry_run=False,
            nocfo_configured=False,
            missing_env=missing_env,
            unmapped=unmapped,
        )

    if req.expect_business_key and req.expect_business_key != business_key(creds.business):
        lines.append(
            "The NoCFO business changed since the preview (keys saved in Inställningar?). "
            "Nothing was sent. Preview again before creating drafts."
        )
        return _error_response(
            code="business_changed",
            output="\n".join(lines),
            dry_run=False,
            nocfo_configured=True,
            missing_env=missing_env,
            unmapped=unmapped,
        )

    return _run_nocfo_create(req, drafts, unmapped, lines, creds, data_dir, already, config_payload)


def _fetch_nocfo_lookups(
    creds: Any,
    drafts: List[DraftInvoice],
    unmapped: Dict[str, float],
    *,
    dry_run: bool,
) -> Tuple[Optional[Dict[int, Dict[str, Any]]], Optional[Dict[int, Dict[str, Any]]], Optional[Dict[str, Any]]]:
    """Read products and contacts from NoCFO (read-only)."""
    products: Dict[int, Dict[str, Any]] = {}
    for pid in sorted({pid for d in drafts for pid in d.product_ids}):
        try:
            products[pid] = get_product(creds, pid)
        except NocfoHttpError as exc:
            return None, None, _error_response(
                code="nocfo_read_error",
                output=f"Could not read NoCFO product {pid}: {_http_error_context(exc)}",
                dry_run=dry_run,
                nocfo_configured=True,
                missing_env=[],
                unmapped=unmapped,
                http_status=exc.status,
            )
        except Exception as exc:  # noqa: BLE001
            return None, None, _error_response(
                code="nocfo_read_error",
                output=f"Could not read NoCFO product {pid}: request failed ({type(exc).__name__})",
                dry_run=dry_run,
                nocfo_configured=True,
                missing_env=[],
                unmapped=unmapped,
            )

    contacts: Dict[int, Dict[str, Any]] = {}
    for cid in sorted({d.contact_id for d in drafts}):
        try:
            contacts[cid] = get_contact(creds, cid)
        except NocfoHttpError as exc:
            return None, None, _error_response(
                code="nocfo_read_error",
                output=f"Could not read NoCFO contact {cid}: {_http_error_context(exc)}",
                dry_run=dry_run,
                nocfo_configured=True,
                missing_env=[],
                unmapped=unmapped,
                http_status=exc.status,
            )
        except Exception as exc:  # noqa: BLE001
            return None, None, _error_response(
                code="nocfo_read_error",
                output=f"Could not read NoCFO contact {cid}: request failed ({type(exc).__name__})",
                dry_run=dry_run,
                nocfo_configured=True,
                missing_env=[],
                unmapped=unmapped,
            )
    return products, contacts, None


def _run_nocfo_dry_run(
    req: NocfoBridgeRequest,
    drafts: List[DraftInvoice],
    unmapped: Dict[str, float],
    lines: List[str],
    creds: Any,
    nocfo_configured: bool,
    missing_env: List[str],
    data_dir: Optional[Path],
) -> Dict[str, Any]:
    seen: Dict[str, NocfoOpRow] = {}
    if creds is not None:
        try:
            seen = blocking_markers(creds.business, data_dir=data_dir)
        except NocfoOplogError as exc:
            return _error_response(
                code="oplog_error",
                output=redact_credentials(str(exc), creds),
                dry_run=True,
                nocfo_configured=nocfo_configured,
                missing_env=missing_env,
                unmapped=unmapped,
            )

    products: Dict[int, Dict[str, Any]] = placeholder_products(drafts)
    contacts: Dict[int, Dict[str, Any]] = {}
    receiver_checked = False

    if req.check_receiver and creds is not None:
        to_check = [d for d in drafts if req.force_new or blocking_op(seen, d) is None]
        fetched_products, fetched_contacts, err = _fetch_nocfo_lookups(creds, to_check, unmapped, dry_run=True)
        if err is not None:
            return err
        assert fetched_products is not None and fetched_contacts is not None
        products.update(fetched_products)
        contacts = fetched_contacts
        receiver_checked = True

    results: List[Dict[str, Any]] = []
    previewed = skipped = blocked = 0
    for draft in drafts:
        payload = draft.payload(products, req.payment_days)
        contact_name = str((contacts.get(draft.contact_id) or {}).get("name") or "").strip() or None
        entry = _draft_base_dict(draft, contact_name)
        spec = build_timesheet_spec(draft, customer_name=contact_name)
        entry["payload"] = payload
        entry["receiverChecked"] = receiver_checked and draft.contact_id in contacts
        entry["attachment"] = spec.to_dict(status="planned" if req.attach_timesheet else "skipped")
        lines.append(_draft_header_line(draft))
        for row, _ in draft.rows:
            lines.append(f"  {row.day}  {row.project}  {row.hours:.2f} h")
        if req.attach_timesheet:
            lines.append(f"  Attachment: {spec.summary_line()}")

        prior = blocking_op(seen, draft)
        if prior and not req.force_new:
            reason_code = "pending_attempt" if prior.status == "pending" else "already_created"
            msg = skip_reason(prior)
            entry.update({
                "status": "would_skip",
                "reason": reason_code,
                "invoiceId": prior.invoice_id or None,
                "createdAt": prior.created_at,
                "missingFields": [],
                "message": msg,
            })
            lines.append(msg)
            skipped += 1
        elif draft.contact_id in contacts:
            missing = missing_receiver_fields(contacts[draft.contact_id])
            if missing:
                msg = missing_receiver_message(draft.contact_id, missing)
                entry.update({
                    "status": "blocked",
                    "reason": "missing_receiver_fields",
                    "missingFields": missing,
                    "message": msg,
                })
                lines.append(msg)
                blocked += 1
            else:
                entry.update({"status": "preview", "missingFields": [], "message": "Ready to create as DRAFT in NoCFO."})
                lines.append(json.dumps(payload, indent=2, ensure_ascii=False))
                previewed += 1
        else:
            entry.update({"status": "preview", "missingFields": [], "message": "Offline preview; receiver not checked."})
            lines.append(json.dumps(payload, indent=2, ensure_ascii=False))
            previewed += 1
        results.append(entry)

    lines.append(
        "Dry run: nothing was sent to NoCFO."
        + ("" if receiver_checked else " The receiver was not checked.")
    )
    return {
        "ok": blocked == 0,
        "dryRun": True,
        "data": {
            "code": "blocked" if blocked else "ok",
            "nocfoConfigured": nocfo_configured,
            "businessKey": business_key(creds.business) if creds is not None else None,
            "missingEnv": missing_env,
            "receiverChecked": receiver_checked,
            "drafts": results,
            "unmapped": unmapped,
            "summary": {
                "created": 0,
                "skipped": skipped,
                "blocked": blocked,
                "failed": 0,
                "previewed": previewed,
                "attached": 0,
                "attachmentFailed": 0,
            },
        },
        "output": redact_credentials("\n".join(lines), creds),
    }


def _run_nocfo_create(
    req: NocfoBridgeRequest,
    drafts: List[DraftInvoice],
    unmapped: Dict[str, float],
    lines: List[str],
    creds: Any,
    data_dir: Optional[Path],
    already: Dict[Tuple[str, str], float],
    config_payload: Dict[str, Any],
) -> Dict[str, Any]:
    try:
        seen = blocking_markers(creds.business, data_dir=data_dir)
    except NocfoOplogError as exc:
        return _error_response(
            code="oplog_error",
            output=redact_credentials(str(exc), creds),
            dry_run=False,
            nocfo_configured=True,
            missing_env=[],
            unmapped=unmapped,
        )

    to_create = [d for d in drafts if req.force_new or blocking_op(seen, d) is None]
    products, contacts, err = _fetch_nocfo_lookups(creds, to_create, unmapped, dry_run=False)
    if err is not None:
        return err
    assert products is not None and contacts is not None

    results: List[Dict[str, Any]] = []
    created = skipped = blocked = failed = attached = attachment_failed = 0
    for draft in drafts:
        contact_name = str((contacts.get(draft.contact_id) or {}).get("name") or "").strip() or None
        entry = _draft_base_dict(draft, contact_name)
        spec = build_timesheet_spec(draft, customer_name=contact_name)
        lines.append(_draft_header_line(draft))
        for row, _ in draft.rows:
            lines.append(f"  {row.day}  {row.project}  {row.hours:.2f} h")

        prior = blocking_op(seen, draft)
        if prior and not req.force_new:
            reason_code = "pending_attempt" if prior.status == "pending" else "already_created"
            msg = skip_reason(prior)
            entry.update({
                "status": "skipped",
                "reason": reason_code,
                "invoiceId": prior.invoice_id or None,
                "createdAt": prior.created_at,
                "missingFields": [],
                "message": msg,
            })
            lines.append(msg)
            skipped += 1
            results.append(entry)
            continue

        missing = missing_receiver_fields(contacts[draft.contact_id])
        if missing:
            msg = missing_receiver_message(draft.contact_id, missing)
            entry.update({
                "status": "blocked",
                "reason": "missing_receiver_fields",
                "missingFields": missing,
                "message": msg,
            })
            lines.append(msg)
            blocked += 1
            results.append(entry)
            continue

        body = draft.payload(products, req.payment_days)
        body_hash = payload_hash(body)
        key = ""

        def make_op(status: str, invoice_id: str = "") -> NocfoOpRow:
            return NocfoOpRow(
                marker=draft.marker,
                business=creds.business,
                invoice_id=invoice_id,
                contact_id=draft.contact_id,
                status=status,
                total_hours=draft.total_hours,
                payload_hash=body_hash,
                idempotency_key=key,
            )

        # Re-read and claim under the shared cross-process lock right before POSTing,
        # so a concurrent `gittan nocfo-invoice` run cannot slip in during lookups.
        try:
            with oplog_lock(data_dir=data_dir):
                fresh_prior = blocking_op(blocking_markers(creds.business, data_dir=data_dir), draft)
                if fresh_prior and not req.force_new:
                    reason_code = "pending_attempt" if fresh_prior.status == "pending" else "already_created"
                    msg = skip_reason(fresh_prior)
                    entry.update({
                        "status": "skipped",
                        "reason": reason_code,
                        "invoiceId": fresh_prior.invoice_id or None,
                        "createdAt": fresh_prior.created_at,
                        "missingFields": [],
                        "message": msg,
                    })
                    lines.append(msg)
                    skipped += 1
                    results.append(entry)
                    continue
                if not req.force_new and invoiced_hours(data_dir) != already:
                    raise NocfoOplogError("Hours were invoiced while this draft was being made. Nothing was sent. Preview again.")
                if (
                    fresh_prior
                    and fresh_prior.status == "pending"
                    and fresh_prior.payload_hash == body_hash
                    and fresh_prior.idempotency_key
                ):
                    key = fresh_prior.idempotency_key
                else:
                    key = str(uuid.uuid4())
                record_op(make_op("pending"), data_dir=data_dir)
        except (NocfoOplogError, InvoicedTimeError) as exc:
            msg = redact_credentials(str(exc), creds)
            entry.update({"status": "failed", "reason": "oplog_error", "message": msg})
            lines.append(msg)
            failed += 1
            results.append(entry)
            continue
        except OSError as exc:
            msg = f"Could not write the local NoCFO op-log ({exc}); nothing was sent."
            entry.update({"status": "failed", "reason": "oplog_write_error", "message": msg})
            lines.append(msg)
            failed += 1
            results.append(entry)
            continue

        try:
            response = create_draft_invoice(creds, body, idempotency_key=key)
        except NocfoHttpError as exc:
            failed += 1
            if exc.definitely_not_created:
                warning = None
                try:
                    with oplog_lock(data_dir=data_dir):
                        record_op(make_op("rejected"), data_dir=data_dir)
                except OSError as op_exc:
                    warning = (
                        f"Warning: could not record rejection in the local op-log ({op_exc}); "
                        "the attempt stays marked pending until resolved."
                    )
                field_errors = exc.field_error_keys()
                msg = redact_credentials(_rejection_message(exc), creds)
                entry.update({
                    "status": "rejected",
                    "reason": "precondition_failed" if exc.status == 412 else "http_rejected",
                    "httpStatus": exc.status,
                    "fieldErrors": field_errors,
                    "message": msg,
                    **({"warning": warning} if warning else {}),
                })
                lines.append(msg)
                if warning:
                    lines.append(warning)
            else:
                msg = (
                    f"Failed with an unknown outcome ({_http_error_context(exc)}). A draft may exist in NoCFO; "
                    "check there before re-running."
                )
                entry.update({
                    "status": "unknown_outcome",
                    "reason": "unknown_outcome",
                    "httpStatus": exc.status,
                    "message": msg,
                })
                lines.append(msg)
            results.append(entry)
            continue
        except Exception as exc:  # noqa: BLE001 - outcome unknown: keep pending
            failed += 1
            msg = (
                f"Failed with an unknown outcome ({type(exc).__name__}). A draft may exist in NoCFO; "
                "check there before re-running."
            )
            entry.update({"status": "unknown_outcome", "reason": "unknown_outcome", "message": msg})
            lines.append(msg)
            results.append(entry)
            continue

        invoice_id = str(response.get("id"))
        invoice_status = str(response.get("status") or "DRAFT")
        created += 1
        msg = f"Created NoCFO draft invoice id={invoice_id} (status {invoice_status})."
        lines.append(msg)
        warnings: List[str] = []
        try:
            # First: until the rows are kept, the op-log below is what stops a repeat.
            customer = customer_of([r.project for r, _ in draft.rows], billing_layer(config_payload, data_dir))
            record_invoiced_draft(draft, body, invoice_id, customer, data_dir=data_dir)
            already = invoiced_hours(data_dir)
        except (OSError, InvoicedTimeError) as exc:
            kept_warn = f"Warning: could not remember which hours draft {invoice_id} holds ({exc}). The period stays blocked instead."
            warnings.append(kept_warn)
            lines.append(kept_warn)
        try:
            with oplog_lock(data_dir=data_dir):
                record_op(make_op("created", invoice_id), data_dir=data_dir)
        except OSError as exc:
            oplog_warn = (
                f"Warning: could not record draft {invoice_id} in the local op-log ({exc}); "
                "it stays marked pending, so this period is still protected from a repeat."
            )
            warnings.append(oplog_warn)
            lines.append(oplog_warn)

        if req.attach_timesheet:
            att = attach_timesheet_to_draft(
                creds,
                draft,
                invoice_id,
                customer_name=contact_name,
                idempotency_key=key,
                upload_fn=upload_file,
                get_invoice_fn=get_draft_invoice,
                attach_fn=attach_files_to_draft_invoice,
            )
            entry["attachment"] = att.to_dict()
            if att.status == "attached":
                attached += 1
                lines.append(
                    f"Attached timesheet PDF {att.spec.filename} "
                    f"(file id={att.attachment_id}) to draft {invoice_id}."
                )
            else:
                attachment_failed += 1
                if att.warning:
                    warnings.append(att.warning)
                    lines.append(att.warning)
        else:
            entry["attachment"] = spec.to_dict(status="skipped")

        combined_warning = " ".join(warnings) if warnings else None
        entry.update({
            "status": "created",
            "invoiceId": invoice_id,
            "invoiceStatus": invoice_status,
            "missingFields": [],
            "message": msg,
            **({"warning": combined_warning} if combined_warning else {}),
        })
        results.append(entry)

    summary_line = (
        f"NoCFO summary: created={created}, skipped={skipped}, blocked={blocked}, failed={failed}"
    )
    if attached or attachment_failed:
        summary_line += f", attached={attached}, attachment_failed={attachment_failed}"
    lines.append(summary_line)
    if created:
        lines.append("Next: open the draft in NoCFO, check rows and VAT, then accept and send it there.")

    ok = failed == 0 and blocked == 0
    if ok and attachment_failed > 0:
        code = "partial_success"
    elif ok:
        code = "ok"
    elif blocked and not failed:
        code = "blocked"
    else:
        code = "failed"
    return {
        "ok": ok,
        "dryRun": False,
        "data": {
            "code": code,
            "nocfoConfigured": True,
            "businessKey": business_key(creds.business),
            "missingEnv": [],
            "receiverChecked": True,
            "drafts": results,
            "unmapped": unmapped,
            "summary": {
                "created": created,
                "skipped": skipped,
                "blocked": blocked,
                "failed": failed,
                "previewed": 0,
                "attached": attached,
                "attachmentFailed": attachment_failed,
            },
        },
        "output": redact_credentials("\n".join(lines), creds),
    }
