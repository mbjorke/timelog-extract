"""Bridge operation for `/__gittan/invoiced` (what has been invoiced, and the work report).

- ``show``: every record in force (``core/invoiced_time.py``).
- ``record``: hours that leave Gittan in a work report, to be invoiced somewhere else.
  Only approved hours that no invoice holds yet are taken. The price comes from the
  customer file, never from the request. A NoCFO draft whose rows Gittan does not know
  (made before they were kept, or never answered) stops it with ``code: maybe_invoiced``
  until the person has looked and sends ``checked: true``.
- ``pdf``: the work report of a record, as often as it is needed.
- ``undo``: the report was not invoiced after all, or the draft was deleted.
"""

from __future__ import annotations

import base64
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.block_edits import MAX_TEXT
from core.bridge_reported import MAX_ORIGIN_REFS, BadRequest, parse_day, parse_text
from core.invoiced_time import (
    Invoiced,
    InvoicedRow,
    InvoicedTimeError,
    invoiced_hours,
    load_invoiced,
    record_invoiced,
    still_to_invoice,
    undo_invoiced,
)
from core.nocfo_invoice import (
    NocfoOplogError,
    NocfoOpRow,
    build_mapping,
    may_hold,
    oplog_lock,
    parse_marker,
)
from core.reported_time import load_records, reported_hours_by_project_day
from core.work_report_pdf import LANGUAGES, render_work_report, report_filename

MAX_ROWS = 1000
_ROUNDING = 0.05  # blocks are rounded one by one, a confirmed day once


def _view(record: Invoiced) -> Dict[str, Any]:
    return {**record.as_dict(), "hours": record.hours, "total": record.total}


def _snapshot(data_dir: Optional[Path]) -> Dict[str, Any]:
    return {"records": [_view(r) for r in load_invoiced(data_dir)]}


def _parse_rows(value: object, rate: float) -> List[InvoicedRow]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ROWS or not all(isinstance(v, dict) for v in value):
        raise BadRequest(f"rows must be a list of 1-{MAX_ROWS} objects")
    out = []
    for item in value:
        hours, text, refs = item.get("hours"), item.get("text", ""), item.get("refs") or []
        if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= 24:
            raise BadRequest("hours must be a number above 0 and at most 24")
        if not isinstance(text, str) or not isinstance(refs, list) or len(refs) > MAX_ORIGIN_REFS:
            raise BadRequest(f"text must be a string and refs a list of at most {MAX_ORIGIN_REFS}")
        out.append(InvoicedRow(
            project=parse_text(item.get("project"), "project"), day=parse_day(item.get("day"), "day"),
            hours=round(float(hours), 2), text=" ".join(text.split())[: MAX_TEXT * 5], rate=rate,
            refs=tuple(sorted({parse_text(r, "refs") for r in refs})),
        ))
    if len({(r.project, r.day) for r in out}) != len(out):
        raise BadRequest("each project and day may appear once")
    return out


class MaybeInvoiced(Exception):
    def __init__(self, op: NocfoOpRow) -> None:
        super().__init__(op)
        self.op = op


def _record(body: dict, billing: dict, projects: List[dict], data_dir: Optional[Path]) -> Invoiced:
    slug = parse_text(body.get("customer"), "customer")
    customer = next((c for c in billing.get("customers") or [] if c.get("slug") == slug), None)
    if customer is None or customer.get("hourly_rate_eur") is None:
        raise BadRequest("the customer has no hourly rate in Gittan")
    rows = _parse_rows(body.get("rows"), float(customer["hourly_rate_eur"]))
    owner = billing.get("projectToCustomer") or {}
    if any(owner.get(r.project) not in (customer.get("customer_keys") or []) for r in rows):
        raise BadRequest("a project here belongs to another customer")
    start, end = parse_day(body.get("from"), "from"), parse_day(body.get("to"), "to")
    if any(not start <= r.day <= end for r in rows):
        raise BadRequest("a row is outside the period")
    left = still_to_invoice(
        reported_hours_by_project_day(records=load_records(data_dir=data_dir)), invoiced_hours(data_dir)
    )
    for r in rows:
        rest = left.get((r.project, r.day), 0.0)
        if rest <= 0 or r.hours > rest + _ROUNDING:
            raise InvoicedTimeError(
                f"{r.project} on {r.day} has {rest:.2f} approved hours left to invoice, "
                f"not {r.hours:.2f}. Reload the page and look again."
            )
    if body.get("checked") is not True:
        mapping = build_mapping(projects)
        days: Dict[int, List[str]] = {}
        for r in rows:
            if r.project in mapping:
                days.setdefault(mapping[r.project].contact_id, []).append(r.day)
        op = may_hold(days, data_dir=data_dir)
        if op is not None:
            raise MaybeInvoiced(op)
    record = Invoiced("file", slug, str(customer.get("display_name") or slug), start, end, tuple(rows))
    record_invoiced(record, data_dir)
    return record


def _pdf(record: Invoiced, language: str) -> Dict[str, Any]:
    return {
        "filename": report_filename(record, language),
        "contentType": "application/pdf",
        "base64": base64.b64encode(render_work_report(record, language)).decode("ascii"),
    }


def handle_invoiced(
    body: dict, *, billing: Callable[[], dict], projects: Callable[[], List[dict]], data_dir: Optional[Path], lock: threading.Lock
) -> Tuple[int, dict]:
    action = body.get("action")
    try:
        if action == "show":
            return 200, {"ok": True, "data": _snapshot(data_dir), "output": ""}
        if action == "record":
            # The same lock as a NoCFO draft takes, so one block of hours cannot go to both.
            with lock, oplog_lock(data_dir=data_dir):
                record = _record(body, billing(), projects(), data_dir)
            return 200, {"ok": True, "data": {**_snapshot(data_dir), "id": record.id}, "output": ""}
        if action == "pdf":
            language = body.get("language", "sv")
            if language not in LANGUAGES:
                raise BadRequest(f"language must be one of {', '.join(LANGUAGES)}")
            wanted = next((r for r in load_invoiced(data_dir) if r.id == body.get("id")), None)
            if wanted is None:
                raise BadRequest("no such record")
            return 200, {"ok": True, "data": _pdf(wanted, language), "output": ""}
        if action == "undo":
            with lock, oplog_lock(data_dir=data_dir):
                if not undo_invoiced(parse_text(body.get("id"), "id"), data_dir):
                    raise BadRequest("no such record")
            return 200, {"ok": True, "data": _snapshot(data_dir), "output": ""}
    except BadRequest as exc:
        return 400, {"error": str(exc)}
    except MaybeInvoiced as exc:
        parsed = parse_marker(exc.op.marker)
        data = {
            "code": "maybe_invoiced", "invoiceId": exc.op.invoice_id or None,
            "from": parsed[1] if parsed else None, "to": parsed[2] if parsed else None,
        }
        return 200, {"ok": False, "data": data, "output": "A NoCFO draft may hold these hours already. Look in NoCFO first."}
    except (InvoicedTimeError, NocfoOplogError) as exc:
        return 200, {"ok": False, "data": None, "output": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save what was invoiced: {exc}"}
    return 400, {"error": "action must be show, record, pdf or undo"}
