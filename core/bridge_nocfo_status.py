"""Read-only bridge operation for ``GET /__gittan/nocfo-invoice/status``.

Reads known draft invoice IDs from the local NoCFO op-log
(``<gittan data dir>/nocfo_oplog.jsonl``) and/or explicitly requested ``ids``
query parameters, and queries NoCFO's ``GET /v1/invoicing/{business}/invoice/{id}/``
via :func:`core.nocfo_client.get_draft_invoice`.

Safety invariants:
- Strictly read-only: never creates, updates, accepts, sends, or deletes
  invoices in NoCFO, and never mutates the local op-log.
- NoCFO credentials are read only from the bridge process environment
  (``NOCFO_API_TOKEN``, ``NOCFO_BUSINESS``) — never accepted via query params
  and scrubbed from every response and error via :func:`redact_credentials`.
- Per-draft failures (404 deleted, HTTP errors, network timeouts) are isolated
  to that draft entry instead of crashing the batch.
- Fetches run with bounded concurrency and an overall wall-clock budget so a
  NoCFO outage cannot stall a single ``GET`` request indefinitely.
"""

from __future__ import annotations

import inspect
import math
import os
import re
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl

from core.bridge_reported import BadRequest, parse_day
from core.config import load_projects_config_payload
from core.nocfo_client import (
    ENV_BUSINESS,
    ENV_TOKEN,
    NocfoCredentials,
    NocfoHttpError,
    get_draft_invoice,
    redact_credentials,
    resolve_nocfo_credentials,
)
from core.nocfo_invoice import (
    NocfoOplogError,
    NocfoOpRow,
    build_mapping,
    created_draft_ops,
    parse_marker,
)

MAX_STATUS_IDS = 50
DEFAULT_STATUS_MAX_WORKERS = 4
DEFAULT_PER_REQUEST_TIMEOUT_SECONDS = 8.0
DEFAULT_STATUS_DEADLINE_SECONDS = 25.0

_ALLOWED_QUERY_KEYS = frozenset({"from", "to", "ids", "offset", "limit"})
_POSITIVE_INT_RE = re.compile(r"[1-9]\d{0,15}")
_NON_NEGATIVE_INT_RE = re.compile(r"0|[1-9]\d{0,15}")
_MAX_SAFE_INT = 2**53 - 1


@dataclass(frozen=True)
class NocfoStatusRequest:
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    ids: Tuple[int, ...] = ()
    offset: int = 0
    limit: int = MAX_STATUS_IDS


def _parse_invoice_id(raw: str) -> int:
    token = raw.strip()
    if not token or token != raw or not _POSITIVE_INT_RE.fullmatch(token):
        raise BadRequest("ids must be positive whole numbers (comma-separated or repeated)")
    value = int(token)
    if value > _MAX_SAFE_INT:
        raise BadRequest("ids must be positive whole numbers below 2^53")
    return value


def _parse_offset(raw: str) -> int:
    token = raw.strip()
    if not token or token != raw or not _NON_NEGATIVE_INT_RE.fullmatch(token):
        raise BadRequest("offset must be a non-negative whole number")
    value = int(token)
    if value > _MAX_SAFE_INT:
        raise BadRequest("offset must be a non-negative whole number below 2^53")
    return value


def _parse_limit(raw: str) -> int:
    token = raw.strip()
    if not token or token != raw or not _POSITIVE_INT_RE.fullmatch(token):
        raise BadRequest(f"limit must be a whole number between 1 and {MAX_STATUS_IDS}")
    value = int(token)
    if value < 1 or value > MAX_STATUS_IDS:
        raise BadRequest(f"limit must be a whole number between 1 and {MAX_STATUS_IDS}")
    return value


def parse_nocfo_status_query(query: str) -> NocfoStatusRequest:
    """Strictly parse query params for ``GET /__gittan/nocfo-invoice/status``."""
    pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=False)
    grouped: Dict[str, List[str]] = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)

    unknown = sorted(k for k in grouped if k not in _ALLOWED_QUERY_KEYS)
    if unknown:
        raise BadRequest(f"unsupported query parameter(s): {', '.join(unknown)}")

    raw_from_list = grouped.get("from", [])
    raw_to_list = grouped.get("to", [])
    if len(raw_from_list) > 1 or len(raw_to_list) > 1:
        raise BadRequest("from and to may each be provided at most once")

    raw_from = raw_from_list[0] if raw_from_list else None
    raw_to = raw_to_list[0] if raw_to_list else None
    if (raw_from is None) != (raw_to is None):
        raise BadRequest("from and to must be provided together")

    date_from: Optional[str] = None
    date_to: Optional[str] = None
    if raw_from is not None and raw_to is not None:
        date_from = parse_day(raw_from, "from")
        date_to = parse_day(raw_to, "to")
        if date_from > date_to:
            raise BadRequest("from must be on or before to")

    raw_offset_list = grouped.get("offset", [])
    if len(raw_offset_list) > 1:
        raise BadRequest("offset may be provided at most once")
    offset = _parse_offset(raw_offset_list[0]) if raw_offset_list else 0

    raw_limit_list = grouped.get("limit", [])
    if len(raw_limit_list) > 1:
        raise BadRequest("limit may be provided at most once")
    limit = _parse_limit(raw_limit_list[0]) if raw_limit_list else MAX_STATUS_IDS

    parsed_ids: List[int] = []
    seen_ids: set[int] = set()
    for raw_group in grouped.get("ids", []):
        if not raw_group:
            raise BadRequest("ids must not be empty")
        for part in raw_group.split(","):
            inv_id = _parse_invoice_id(part)
            if inv_id not in seen_ids:
                seen_ids.add(inv_id)
                parsed_ids.append(inv_id)
                if len(parsed_ids) > MAX_STATUS_IDS:
                    raise BadRequest(f"at most {MAX_STATUS_IDS} ids may be requested at once")

    return NocfoStatusRequest(
        date_from=date_from,
        date_to=date_to,
        ids=tuple(parsed_ids),
        offset=offset,
        limit=limit,
    )


def _missing_env_names() -> List[str]:
    return [name for name in (ENV_TOKEN, ENV_BUSINESS) if not (os.environ.get(name) or "").strip()]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _customer_names_by_contact(projects_config: Path) -> Dict[int, str]:
    """Best-effort contact_id -> customer display name fallback from projects config."""
    try:
        payload = load_projects_config_payload(projects_config)
    except (OSError, ValueError):
        return {}
    by_contact: Dict[int, set[str]] = {}
    for entry in build_mapping(payload.get("projects", [])).values():
        if entry.customer:
            by_contact.setdefault(entry.contact_id, set()).add(entry.customer)
    return {cid: next(iter(names)) for cid, names in by_contact.items() if len(names) == 1}


def _opt_str(value: Any) -> Optional[str]:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _opt_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return None


def _opt_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return round(num, 2) if math.isfinite(num) else None
    return None


def _opt_bool(value: Any) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def _attachment_ids(raw: Any) -> List[int]:
    if not isinstance(raw, list):
        return []
    out: List[int] = []
    for item in raw:
        if not isinstance(item, bool) and isinstance(item, int) and item not in out:
            out.append(item)
    return out


def _base_entry(
    invoice_id: int,
    op: Optional[NocfoOpRow],
    fallback_customers: Dict[int, str],
) -> Dict[str, Any]:
    contact_id: Optional[int] = op.contact_id if op is not None else None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    if op is not None:
        parsed = parse_marker(op.marker)
        if parsed is not None:
            _, date_from, date_to = parsed
    customer_name = fallback_customers.get(contact_id) if contact_id is not None else None
    return {
        "invoiceId": str(invoice_id),
        "marker": op.marker if op is not None else None,
        "contactId": contact_id,
        "customerName": customer_name,
        "dateFrom": date_from,
        "dateTo": date_to,
        "totalHours": round(float(op.total_hours), 2) if op is not None else None,
        "recordedAt": op.created_at if op is not None else None,
    }


def _extract_live_fields(
    invoice: Dict[str, Any],
    entry: Dict[str, Any],
    fallback_customers: Dict[int, str],
) -> Dict[str, Any]:
    """Map verified NoCFO OpenAPI ``Invoice`` fields into a bridge status entry."""
    receiver = _opt_int(invoice.get("receiver"))
    if entry.get("contactId") is None and receiver is not None:
        entry["contactId"] = receiver

    receiver_info = invoice.get("receiver_info")
    live_name = _opt_str(receiver_info.get("name")) if isinstance(receiver_info, dict) else None
    if live_name:
        entry["customerName"] = live_name
    elif entry.get("customerName") is None and entry.get("contactId") is not None:
        entry["customerName"] = fallback_customers.get(entry["contactId"])

    raw_status = _opt_str(invoice.get("status"))
    invoice_status = raw_status.upper() if raw_status else None
    attachments = _attachment_ids(invoice.get("attachments"))

    entry.update({
        "state": "ok",
        "invoiceStatus": invoice_status,
        "invoiceNumber": _opt_int(invoice.get("invoice_number")),
        "friendlyName": _opt_str(invoice.get("friendly_name")),
        "invoicingDate": _opt_str(invoice.get("invoicing_date")),
        "dueDate": _opt_str(invoice.get("due_date")),
        "paymentDate": _opt_str(invoice.get("payment_date")),
        "lastDeliveryAt": _opt_str(invoice.get("last_delivery_at")),
        "invoiceCreatedAt": _opt_str(invoice.get("created_at")),
        "updatedAt": _opt_str(invoice.get("updated_at")),
        "totalAmount": _opt_float(invoice.get("total_amount")),
        "totalVatAmount": _opt_float(invoice.get("total_vat_amount")),
        "currency": _opt_str(invoice.get("currency")),
        "attachmentIds": attachments,
        "attachmentCount": len(attachments),
        "isEditable": _opt_bool(invoice.get("is_editable")),
        "isDeletable": _opt_bool(invoice.get("is_deletable")),
        "isSendable": _opt_bool(invoice.get("is_sendable")),
        "isPastDue": _opt_bool(invoice.get("is_past_due")),
        "deliveryMethod": _opt_str(invoice.get("delivery_method")),
    })
    return entry


def _pagination_fields(total_matched: int, offset: int, limit: int, page_count: int) -> Dict[str, Any]:
    remaining = max(0, total_matched - (offset + page_count))
    has_more = remaining > 0
    return {
        "totalMatched": total_matched,
        "offset": offset,
        "limit": limit,
        "remaining": remaining,
        "hasMore": has_more,
        "nextOffset": (offset + page_count) if has_more else None,
    }


def _empty_summary(*, total_matched: int = 0, remaining: int = 0, truncated: bool = False) -> Dict[str, Any]:
    return {
        "total": 0,
        "totalMatched": total_matched,
        "remaining": remaining,
        "truncated": truncated,
        "found": 0,
        "deleted": 0,
        "errors": 0,
        "byStatus": {},
    }


def _http_error_summary(exc: NocfoHttpError) -> str:
    keys = exc.field_error_keys()
    if keys:
        return f"HTTP {exc.status}: {', '.join(keys)}"
    return f"HTTP {exc.status}"


def _supports_timeout_kwarg(fn: Callable[..., Any]) -> bool:
    """Return True if ``fn`` (or a mock's callable ``side_effect``) accepts ``timeout``."""
    target = getattr(fn, "side_effect", None)
    check = target if callable(target) else fn
    try:
        sig = inspect.signature(check)
    except (TypeError, ValueError):
        return False
    if "timeout" in sig.parameters:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _fetch_batch_bounded(
    page_ids: List[int],
    creds: NocfoCredentials,
    fetcher: Callable[..., Dict[str, Any]],
    *,
    max_workers: int,
    total_timeout_seconds: float,
    per_request_timeout_seconds: float,
) -> List[Tuple[str, Any]]:
    """Fetch invoices with bounded concurrency and an overall wall-clock deadline."""
    effective_workers = max(1, min(int(max_workers), len(page_ids)))
    per_req_cap = max(0.05, float(per_request_timeout_seconds))
    deadline = time.monotonic() + max(0.0, float(total_timeout_seconds))
    pass_timeout = _supports_timeout_kwarg(fetcher)

    def _fetch_one(inv_id: int) -> Tuple[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ("deadline", None)
        req_timeout = min(per_req_cap, remaining)
        try:
            invoice = (
                fetcher(creds, inv_id, timeout=req_timeout)
                if pass_timeout
                else fetcher(creds, inv_id)
            )
            if not isinstance(invoice, dict):
                raise RuntimeError("NoCFO returned an unexpected invoice response")
            return ("ok", invoice)
        except NocfoHttpError as exc:
            return ("http_error", exc)
        except TimeoutError as exc:
            return ("timeout_exc", exc)
        except Exception as exc:  # noqa: BLE001 - isolate per-draft failure
            return ("error", exc)

    outcomes: List[Optional[Tuple[str, Any]]] = [None] * len(page_ids)
    # Do not use ``with ThreadPoolExecutor``: its __exit__ waits for slow threads
    # even after the wall-clock deadline has elapsed.
    pool = ThreadPoolExecutor(max_workers=effective_workers)
    try:
        future_to_idx: Dict[Future[Tuple[str, Any]], int] = {
            pool.submit(_fetch_one, inv_id): idx for idx, inv_id in enumerate(page_ids)
        }
        pending = set(future_to_idx)
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            for fut in done:
                idx = future_to_idx[fut]
                try:
                    outcomes[idx] = fut.result()
                except Exception as exc:  # noqa: BLE001
                    outcomes[idx] = ("error", exc)
        for fut in pending:
            fut.cancel()
            outcomes[future_to_idx[fut]] = ("deadline", None)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return [outcome if outcome is not None else ("deadline", None) for outcome in outcomes]


def run_nocfo_invoice_status(
    req: NocfoStatusRequest,
    projects_config: Path,
    data_dir: Optional[Path] = None,
    *,
    get_invoice_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    max_workers: int = DEFAULT_STATUS_MAX_WORKERS,
    total_timeout_seconds: float = DEFAULT_STATUS_DEADLINE_SECONDS,
    per_request_timeout_seconds: float = DEFAULT_PER_REQUEST_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Fetch live NoCFO status for known/requested drafts (strictly read-only)."""
    checked_at = _utc_now_iso()
    missing_env = _missing_env_names()
    creds = resolve_nocfo_credentials()
    if creds is None:
        return {
            "ok": False,
            "data": {
                "code": "missing_credentials",
                "nocfoConfigured": False,
                "missingEnv": missing_env,
                "checkedAt": checked_at,
                **_pagination_fields(0, req.offset, req.limit, 0),
                "drafts": [],
                "summary": _empty_summary(),
            },
            "output": f"Missing NoCFO credentials: set {ENV_TOKEN} and {ENV_BUSINESS}",
        }

    try:
        all_created = created_draft_ops(creds.business, data_dir=data_dir)
        period_created = (
            created_draft_ops(
                creds.business,
                data_dir=data_dir,
                date_from=req.date_from,
                date_to=req.date_to,
            )
            if req.date_from is not None and req.date_to is not None
            else all_created
        )
    except NocfoOplogError as exc:
        return {
            "ok": False,
            "data": {
                "code": "oplog_error",
                "nocfoConfigured": True,
                "missingEnv": [],
                "checkedAt": checked_at,
                **_pagination_fields(0, req.offset, req.limit, 0),
                "drafts": [],
                "summary": _empty_summary(),
            },
            "output": redact_credentials(str(exc), creds),
        }

    op_by_id: Dict[int, NocfoOpRow] = {int(op.invoice_id): op for op in all_created}

    all_target_ids: List[int] = []
    seen: set[int] = set()
    for inv_id in req.ids:
        if inv_id not in seen:
            seen.add(inv_id)
            all_target_ids.append(inv_id)
    if not req.ids or req.date_from is not None:
        for op in period_created:
            inv_id = int(op.invoice_id)
            if inv_id not in seen:
                seen.add(inv_id)
                all_target_ids.append(inv_id)

    total_matched = len(all_target_ids)
    page_ids = all_target_ids[req.offset : req.offset + req.limit]
    page_meta = _pagination_fields(total_matched, req.offset, req.limit, len(page_ids))

    if not page_ids:
        msg = (
            f"No drafts at offset {req.offset} ({total_matched} total matched)."
            if total_matched > 0
            else "No NoCFO drafts recorded for this period."
        )
        return {
            "ok": True,
            "data": {
                "code": "no_drafts",
                "nocfoConfigured": True,
                "missingEnv": [],
                "checkedAt": checked_at,
                **page_meta,
                "drafts": [],
                "summary": _empty_summary(
                    total_matched=total_matched,
                    remaining=page_meta["remaining"],
                    truncated=page_meta["hasMore"],
                ),
            },
            "output": msg,
        }

    fetcher = get_invoice_fn or get_draft_invoice
    fallback_customers = _customer_names_by_contact(projects_config)
    outcomes = _fetch_batch_bounded(
        page_ids,
        creds,
        fetcher,
        max_workers=max_workers,
        total_timeout_seconds=total_timeout_seconds,
        per_request_timeout_seconds=per_request_timeout_seconds,
    )

    results: List[Dict[str, Any]] = []
    lines: List[str] = []
    found = deleted = errors = 0
    by_status: Dict[str, int] = {}

    for inv_id, (kind, payload) in zip(page_ids, outcomes):
        entry = _base_entry(inv_id, op_by_id.get(inv_id), fallback_customers)
        if kind == "ok":
            _extract_live_fields(payload, entry, fallback_customers)
            found += 1
            status_label = entry.get("invoiceStatus") or "UNKNOWN"
            by_status[status_label] = by_status.get(status_label, 0) + 1
            num_part = f" (#{entry['invoiceNumber']})" if entry.get("invoiceNumber") is not None else ""
            att_count = entry["attachmentCount"]
            att_word = "attachment" if att_count == 1 else "attachments"
            msg = f"Invoice #{inv_id}{num_part}: {status_label} ({att_count} {att_word})."
            entry["message"] = msg
            lines.append(msg)
            results.append(entry)
            continue

        if kind == "http_error":
            exc: NocfoHttpError = payload
            if exc.status == 404:
                deleted += 1
                msg = f"Draft #{inv_id} was not found in NoCFO (HTTP 404 — likely deleted)."
                entry.update({
                    "state": "deleted",
                    "invoiceStatus": None,
                    "invoiceNumber": None,
                    "attachmentIds": [],
                    "attachmentCount": 0,
                    "httpStatus": 404,
                    "message": msg,
                })
                lines.append(msg)
            else:
                errors += 1
                err_ctx = redact_credentials(_http_error_summary(exc), creds)
                msg = redact_credentials(f"Could not read draft #{inv_id} from NoCFO ({err_ctx}).", creds)
                entry.update({
                    "state": "error",
                    "invoiceStatus": None,
                    "invoiceNumber": None,
                    "attachmentIds": [],
                    "attachmentCount": 0,
                    "httpStatus": exc.status,
                    "error": err_ctx,
                    "message": msg,
                })
                lines.append(msg)
            results.append(entry)
            continue

        errors += 1
        if kind == "deadline":
            err_ctx = "request timed out (status deadline exceeded)"
            msg = f"Could not read draft #{inv_id} from NoCFO ({err_ctx})."
        elif kind == "timeout_exc":
            err_ctx = "request timed out (TimeoutError)"
            msg = f"Could not read draft #{inv_id} from NoCFO ({err_ctx})."
        else:
            err_ctx = redact_credentials(f"request failed ({type(payload).__name__})", creds)
            msg = redact_credentials(f"Could not read draft #{inv_id} from NoCFO ({err_ctx}).", creds)

        entry.update({
            "state": "error",
            "invoiceStatus": None,
            "invoiceNumber": None,
            "attachmentIds": [],
            "attachmentCount": 0,
            "error": err_ctx,
            "message": msg,
        })
        lines.append(msg)
        results.append(entry)

    if page_meta["hasMore"]:
        lines.append(
            f"Showing {len(results)} of {total_matched} matched drafts "
            f"(offset={req.offset}, remaining={page_meta['remaining']}, nextOffset={page_meta['nextOffset']})."
        )

    total = len(results)
    if errors == 0:
        code = "ok"
    elif found + deleted > 0:
        code = "partial_error"
    else:
        code = "nocfo_read_error"

    return {
        "ok": errors == 0,
        "data": {
            "code": code,
            "nocfoConfigured": True,
            "missingEnv": [],
            "checkedAt": checked_at,
            **page_meta,
            "drafts": results,
            "summary": {
                "total": total,
                "totalMatched": total_matched,
                "remaining": page_meta["remaining"],
                "truncated": page_meta["hasMore"],
                "found": found,
                "deleted": deleted,
                "errors": errors,
                "byStatus": by_status,
            },
        },
        "output": redact_credentials("\n".join(lines), creds),
    }
