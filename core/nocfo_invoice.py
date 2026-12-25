"""Turn approved (confirmed/edited) reported time into NoCFO draft-invoice payloads.

Only time the user already approved with ``gittan reported review`` / ``reported
add`` becomes an invoice row — raw observed sessions never do. One draft per
NoCFO customer contact; one row per project + day, so the customer sees the
same hour basis the user approved.

Pricing, unit and VAT live on the NoCFO **product** (``nocfo_product_id`` per
profile): the row copies them from the product read just before the draft is
created, and Gittan supplies only the hour count. Gittan does not do VAT. The receiver is the profile's ``nocfo_contact_id``.

A local append-only op-log (``<gittan data dir>/nocfo_oplog.jsonl``) records a
``pending`` row before each POST and ``created`` / ``rejected`` after it. A
``pending`` row (an uncertain outcome, e.g. a timeout) blocks another POST for the
contact and any overlapping period until the user checks NoCFO; only a definite
HTTP rejection allows a retry. So does a ``created`` draft from before Gittan kept
its rows. The hours of newer drafts are in ``core/invoiced_time.py`` and are taken
off the next draft instead, whatever its period.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from core.invoiced_time import (
    Invoiced,
    InvoicedRow,
    InvoicedTimeError,
    invoiced_hours,
    record_invoiced,
    recorded_refs,
)

_LOGGER = logging.getLogger(__name__)
_OPLOG_THREAD_LOCKS: Dict[str, threading.Lock] = {}
_OPLOG_THREAD_LOCKS_GUARD = threading.Lock()

OPLOG_FILENAME = "nocfo_oplog.jsonl"
UNCATEGORIZED = "Uncategorized"

# Required InvoiceRowRequest fields per NoCFO's OpenAPI schema: name, unit,
# amount (unit price), vat_rate, vat_code, product_count (quantity). They are
# copied from the referenced NoCFO product, so price and VAT stay owned by NoCFO;
# Gittan only supplies product_count (the approved hours) and a description.
PRODUCT_ROW_FIELDS = ("name", "unit", "vat_rate", "vat_code")
DEFAULT_PAYMENT_DAYS = 14


@dataclass(frozen=True)
class NocfoMapping:
    contact_id: int
    product_id: int
    customer: str = ""


@dataclass
class DraftRow:
    project: str
    day: str
    hours: float
    text: str = ""  # what the operator wrote for the invoice (core/block_edits.py)
    refs: Tuple[str, ...] = ()  # the blocks behind the hours


@dataclass
class DraftInvoice:
    contact_id: int
    date_from: str
    date_to: str
    invoicing_date: str
    rows: List[Tuple[DraftRow, int]] = field(default_factory=list)  # (row, product_id)
    customer_name: str = ""

    @property
    def total_hours(self) -> float:
        return round(sum(r.hours for r, _ in self.rows), 2)

    @property
    def marker(self) -> str:
        """Idempotency key for the local op-log: one draft per contact + period."""
        return f"gittan:{self.contact_id}:{self.date_from}:{self.date_to}"

    @property
    def product_ids(self) -> List[int]:
        return sorted({product_id for _, product_id in self.rows})

    def payload(
        self,
        products: Dict[int, Dict[str, Any]],
        payment_condition_days: int = DEFAULT_PAYMENT_DAYS,
    ) -> Dict[str, Any]:
        """The exact JSON body sent to ``POST /v1/invoicing/{business}/invoice/``.

        ``products`` maps product id -> the NoCFO product record; name, unit,
        VAT-exclusive unit price and VAT come from there, never from Gittan.
        """
        rows = []
        for row, product_id in self.rows:
            product = products[product_id]
            entry = {key: product.get(key) for key in PRODUCT_ROW_FIELDS}
            unit_price = product.get("vat_exclusive_amount")
            entry["amount"] = unit_price if unit_price is not None else product.get("amount")
            entry["product"] = product_id
            entry["product_count"] = row.hours
            entry["description"] = f"{row.day} · {row.text or row.project}"
            rows.append(entry)
        return {
            "receiver": self.contact_id,
            "invoicing_date": self.invoicing_date,
            "payment_condition_days": int(payment_condition_days),
            "description": f"Hours {self.date_from} – {self.date_to}",
            "rows": rows,
        }


# NoCFO rejects a draft (HTTP 412) when these are blank. Email is not required.
RECEIVER_ADDRESS_FIELDS = ("invoicing_street", "invoicing_city", "invoicing_postal_code")


def missing_receiver_fields(contact: Dict[str, Any]) -> List[str]:
    """Invoicing details still empty on a NoCFO contact, in a stable order.

    A ``BUSINESS`` contact also needs ``contact_business_id``. Other types do
    not, and an email address is never required for a draft.
    """
    missing = [name for name in RECEIVER_ADDRESS_FIELDS if not str(contact.get(name) or "").strip()]
    if str(contact.get("type") or "").strip().upper() == "BUSINESS":
        if not str(contact.get("contact_business_id") or "").strip():
            missing.append("contact_business_id")
    return missing


def _as_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def build_mapping(projects: Iterable[Dict[str, Any]]) -> Dict[str, NocfoMapping]:
    """Project name -> NoCFO contact + product, for profiles that declare both."""
    mapping: Dict[str, NocfoMapping] = {}
    for profile in projects or []:
        if not isinstance(profile, dict):
            continue
        name = str(profile.get("name") or "").strip()
        contact = _as_int(profile.get("nocfo_contact_id"))
        product = _as_int(profile.get("nocfo_product_id"))
        if not name:
            continue
        if contact is None or product is None:
            if profile.get("nocfo_contact_id") or profile.get("nocfo_product_id"):
                _LOGGER.warning("Project %r needs both nocfo_contact_id and nocfo_product_id", name)
            continue
        customer = str(profile.get("customer") or "").strip()
        mapping[name] = NocfoMapping(contact_id=contact, product_id=product, customer=customer)
    return mapping


def build_drafts(
    approved: Dict[Tuple[str, str], float],
    mapping: Dict[str, NocfoMapping],
    date_from: str,
    date_to: str,
    *,
    project_filter: Optional[str] = None,
    invoicing_date: Optional[str] = None,
    texts: Optional[Dict[Tuple[str, str], str]] = None,
    refs: Optional[Dict[Tuple[str, str], Tuple[str, ...]]] = None,
) -> Tuple[List[DraftInvoice], Dict[str, float]]:
    """Group approved ``{(project, day): hours}`` into one draft per contact.

    Returns ``(drafts, unmapped_hours_by_project)``. Uncategorized time and
    projects without a NoCFO mapping are reported, never invoiced. ``texts`` replaces
    the project name in a row's description where the operator wrote one.
    """
    inv_date = invoicing_date or date.today().isoformat()
    drafts: Dict[int, DraftInvoice] = {}
    customers_by_contact: Dict[int, set[str]] = {}
    unmapped: Dict[str, float] = {}
    for (project, day), hours in sorted(approved.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        if not (date_from <= day <= date_to):
            continue
        if project_filter and project != project_filter:
            continue
        hours = round(float(hours), 2)
        if hours <= 0:
            continue
        target = mapping.get(project)
        if project == UNCATEGORIZED or target is None:
            unmapped[project] = round(unmapped.get(project, 0.0) + hours, 2)
            continue
        draft = drafts.setdefault(
            target.contact_id,
            DraftInvoice(target.contact_id, date_from, date_to, inv_date),
        )
        row = DraftRow(project, day, hours, (texts or {}).get((project, day), ""), (refs or {}).get((project, day), ()))
        draft.rows.append((row, target.product_id))
        if target.customer:
            customers_by_contact.setdefault(target.contact_id, set()).add(target.customer)
    for cid, draft in drafts.items():
        names = customers_by_contact.get(cid, set())
        if len(names) == 1:
            draft.customer_name = next(iter(names))
    return [drafts[k] for k in sorted(drafts)], unmapped


# --- local op-log ---------------------------------------------------------


def oplog_path(home: Optional[Path] = None) -> Path:
    from core.config import gittan_data_dir

    return gittan_data_dir(home) / OPLOG_FILENAME


def _resolve_oplog_path(home: Optional[Path] = None, data_dir: Optional[Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / OPLOG_FILENAME
    return oplog_path(home)


def placeholder_products(drafts: Iterable[DraftInvoice]) -> Dict[int, Dict[str, Any]]:
    """Offline stand-ins for the product fields a real run reads from NoCFO."""
    ids = {pid for d in drafts for pid in d.product_ids}
    return {
        pid: {key: f"<from NoCFO product {pid}>" for key in (*PRODUCT_ROW_FIELDS, "vat_exclusive_amount")}
        for pid in ids
    }


def missing_receiver_message(contact_id: int, fields: List[str]) -> str:
    listed = ", ".join(fields)
    return (
        f"Not created: NoCFO contact {contact_id} is missing {listed}. "
        "Fix them on the contact in NoCFO, then run this again. Nothing was sent."
    )


def skip_reason(prior: "NocfoOpRow") -> str:
    if prior.status == "pending":
        return (
            f"Skipped: an earlier attempt on {prior.created_at} did not finish, so a draft may "
            "exist in NoCFO. Check NoCFO, then use --force-new if there is none."
        )
    return (
        f"Skipped: draft {prior.invoice_id} already created for this contact ({op_period(prior)}) "
        f"on {prior.created_at}. Use --force-new to create another."
    )


def payload_hash(payload: Dict[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class NocfoOplogError(RuntimeError):
    """The local NoCFO op-log cannot be read completely."""


@dataclass
class NocfoOpRow:
    marker: str
    business: str
    invoice_id: str
    contact_id: int
    status: str  # pending | created | rejected
    total_hours: float
    payload_hash: str
    idempotency_key: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_ops(home: Optional[Path] = None, *, data_dir: Optional[Path] = None) -> List[NocfoOpRow]:
    path = _resolve_oplog_path(home, data_dir)
    try:
        if not path.is_file():
            return []
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise NocfoOplogError(
            f"NoCFO op-log {path} could not be read ({exc}). Check NoCFO for "
            "drafts already created, then fix permissions or file contents before re-running."
        ) from None
    rows: List[NocfoOpRow] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = NocfoOpRow(**json.loads(line))
            if row.status not in OP_STATUSES:
                raise ValueError(f"unknown status {row.status!r}")
            rows.append(row)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            # Fail closed: this log is the only duplicate-draft guard, so a
            # damaged line must stop creation rather than be skipped.
            raise NocfoOplogError(
                f"NoCFO op-log {path} has an unreadable line ({exc}). Check NoCFO for "
                "drafts already created, then fix or remove that line before re-running."
            ) from None
    return rows


OP_STATUSES = {"pending", "created", "rejected"}
_MARKER_RE = re.compile(r"^gittan:(\d+):(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})$")


def parse_marker(marker: str) -> Optional[Tuple[int, str, str]]:
    """Parse ``gittan:<contact_id>:<date_from>:<date_to>``, or return ``None``."""
    match = _MARKER_RE.fullmatch(marker or "")
    if not match:
        return None
    contact_id = int(match.group(1))
    date_from, date_to = match.group(2), match.group(3)
    try:
        date.fromisoformat(date_from)
        date.fromisoformat(date_to)
    except ValueError:
        return None
    return contact_id, date_from, date_to


def created_draft_ops(
    business: str,
    home: Optional[Path] = None,
    *,
    data_dir: Optional[Path] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> List[NocfoOpRow]:
    """Return unique ``created`` drafts from the op-log for ``business``, newest first.

    When ``date_from`` and ``date_to`` are given, keeps drafts whose marker
    period overlaps ``[date_from, date_to]``. Deduplicates by ``invoice_id``
    (keeping the latest op-log entry for each ID).
    """
    by_id: Dict[str, NocfoOpRow] = {}
    order: List[str] = []
    for row in load_ops(home, data_dir=data_dir):
        if row.business != business or row.status != "created":
            continue
        inv_id = str(row.invoice_id or "").strip()
        if not inv_id or not inv_id.isdigit() or int(inv_id) <= 0:
            continue
        if date_from is not None and date_to is not None:
            parsed = parse_marker(row.marker)
            if parsed is None:
                continue
            _, op_from, op_to = parsed
            if op_to < date_from or op_from > date_to:
                continue
        if inv_id in by_id:
            order.remove(inv_id)
        by_id[inv_id] = row
        order.append(inv_id)
    return [by_id[inv_id] for inv_id in reversed(order)]


def blocking_markers(
    business: str,
    home: Optional[Path] = None,
    *,
    data_dir: Optional[Path] = None,
) -> Dict[str, NocfoOpRow]:
    """Op per marker that blocks a new POST for its contact and period (see ``blocking_op``).

    A ``created`` draft whose rows are in ``core/invoiced_time.py`` does not block:
    its hours are already taken off what is left to invoice.

    Every ``pending`` row is one POST attempt. A ``created`` row settles every
    unsettled attempt with its Idempotency-Key (NoCFO keeps one draft per key);
    a ``rejected`` row settles only the most recent one with that key, so a
    failed ``--force-new`` retry never settles an earlier unknown outcome. A marker blocks
    while it has any ``created`` draft (the latest one is returned) or any
    unsettled ``pending`` attempt. The latest unsettled attempt is returned
    first, else the latest ``created`` draft.
    """
    try:
        followed = recorded_refs("nocfo", _resolve_oplog_path(home, data_dir).parent)
    except InvoicedTimeError as exc:
        raise NocfoOplogError(str(exc)) from None
    last_created: Dict[str, NocfoOpRow] = {}
    unsettled: Dict[str, List[NocfoOpRow]] = {}
    for row in load_ops(home, data_dir=data_dir):
        if row.business != business:
            continue
        open_attempts = unsettled.setdefault(row.marker, [])
        if row.status == "pending":
            open_attempts.append(row)
            continue
        if row.status == "created" and row.idempotency_key:
            # A 2xx for a key means NoCFO holds exactly one draft for it, so
            # every attempt that sent that key is settled by it.
            open_attempts[:] = [a for a in open_attempts if a.idempotency_key != row.idempotency_key]
        else:
            for i in range(len(open_attempts) - 1, -1, -1):
                if open_attempts[i].idempotency_key == row.idempotency_key:
                    del open_attempts[i]
                    break
        if row.status == "created" and row.invoice_id not in followed:
            last_created[row.marker] = row
    blocking: Dict[str, NocfoOpRow] = {}
    for marker, open_attempts in unsettled.items():
        # An unsettled attempt wins over an earlier draft, so a retry of it
        # with the same body reuses its Idempotency-Key.
        if open_attempts:
            blocking[marker] = open_attempts[-1]
        elif marker in last_created:
            blocking[marker] = last_created[marker]
    return blocking


def blocking_op(blocking: Dict[str, NocfoOpRow], draft: DraftInvoice) -> Optional[NocfoOpRow]:
    """What stops ``draft``: its own period, else an overlapping one for the same contact.

    One week and then its whole month are two markers but the same hours.
    """
    if draft.marker in blocking:
        return blocking[draft.marker]
    for marker, row in blocking.items():
        parsed = parse_marker(marker)
        if parsed and parsed[0] == draft.contact_id and parsed[1] <= draft.date_to and parsed[2] >= draft.date_from:
            return row
    return None


def may_hold(days: Dict[int, Iterable[str]], *, data_dir: Optional[Path] = None) -> Optional[NocfoOpRow]:
    """A draft, or an unanswered attempt at one, that may hold hours on these days per contact.

    Only those whose rows Gittan does not know; the others are followed row by row.
    """
    for business in sorted({row.business for row in load_ops(data_dir=data_dir)}):
        for marker, row in blocking_markers(business, data_dir=data_dir).items():
            parsed = parse_marker(marker)
            if parsed and any(parsed[1] <= day <= parsed[2] for day in days.get(parsed[0], ())):
                return row
    return None


def invoiced_meanwhile(draft: DraftInvoice, already: Dict[Tuple[str, str], float], data_dir: Optional[Path] = None) -> bool:
    """Whether hours of this draft were invoiced after it was built from ``already``."""
    now = invoiced_hours(data_dir)
    return any(now.get((r.project, r.day)) != already.get((r.project, r.day)) for r, _ in draft.rows)


def op_period(row: NocfoOpRow) -> str:
    parsed = parse_marker(row.marker)
    return f"{parsed[1]} – {parsed[2]}" if parsed else "an unknown period"


def record_invoiced_draft(
    draft: DraftInvoice, body: Dict[str, Any], invoice_id: str, customer: Tuple[str, str], *, data_dir: Optional[Path] = None
) -> None:
    """Remember the rows of a draft NoCFO made, with the unit prices that were sent."""
    rows = tuple(
        InvoicedRow(row.project, row.day, row.hours, row.text, _as_price(sent.get("amount")), row.refs)
        for (row, _), sent in zip(draft.rows, body["rows"])
    )
    record_invoiced(
        Invoiced("nocfo", customer[0], customer[1] or draft.customer_name, draft.date_from, draft.date_to, rows, ref=invoice_id),
        data_dir,
    )


def _as_price(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _OPLOG_THREAD_LOCKS_GUARD:
        lock = _OPLOG_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _OPLOG_THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def oplog_lock(home: Optional[Path] = None, *, data_dir: Optional[Path] = None) -> Iterator[None]:
    """Cross-process and cross-thread lock guarding op-log check-and-claim."""
    lock_path = _resolve_oplog_path(home, data_dir).with_suffix(".lock")
    tlock = _thread_lock_for(lock_path)
    with tlock:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as fh:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def record_op(
    row: NocfoOpRow,
    home: Optional[Path] = None,
    *,
    data_dir: Optional[Path] = None,
) -> Path:
    """Append one op row and flush it to disk before returning."""
    path = _resolve_oplog_path(home, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(row), sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return path
