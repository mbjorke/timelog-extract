"""What has been invoiced: which approved hours went where, with text and price.

Without this Gittan knew that a NoCFO draft existed for a contact and an exact
period, but not which hours it held. A draft for one week followed by a draft for
the whole month put that week on two invoices, and hours invoiced from a
downloaded work report were not known at all.

Append-only JSONL at ``~/.gittan/invoice/invoiced.jsonl``, one record per invoice
basis that left Gittan:

    {"schema_version": 1, "id": "3f…", "at": "…", "to": "file", "ref": "",
     "customer": "kettu", "customer_name": "Kettu Oy", "from": "2026-11-23",
     "until": "2026-11-29", "rows": [{"project": "kettu-portal", "day":
     "2026-11-23", "hours": 2.5, "text": "Search page", "rate": 95.0,
     "refs": ["2026-11-23T0900"]}]}

``to`` is ``file`` (a downloaded or copied work report, invoiced elsewhere) or
``nocfo`` (``ref`` is the invoice id there). ``{"undo": "<id>"}`` takes a record back,
for a draft that was deleted or a report that was never invoiced.

The hours of a project and day that are still to invoice are the approved hours
minus the hours recorded here, so work approved later the same day is still billed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from core.config import gittan_data_dir

_LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
INVOICED_FILE = Path("invoice") / "invoiced.jsonl"
DESTINATIONS = ("file", "nocfo")
_ID_RE = re.compile(r"[0-9a-f]{12}")
Key = Tuple[str, str]  # (project, day)


class InvoicedTimeError(RuntimeError):
    """The record of invoiced hours cannot be trusted, so nothing new may be invoiced."""


@dataclass(frozen=True)
class InvoicedRow:
    project: str
    day: str
    hours: float
    text: str = ""
    rate: Optional[float] = None
    refs: Tuple[str, ...] = ()

    @property
    def amount(self) -> Optional[float]:
        return None if self.rate is None else round(self.hours * self.rate + 1e-9, 2)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "project": self.project, "day": self.day, "hours": self.hours,
            "text": self.text, "rate": self.rate, "refs": list(self.refs),
        }


@dataclass(frozen=True)
class Invoiced:
    to: str
    customer: str
    customer_name: str
    date_from: str
    date_to: str
    rows: Tuple[InvoicedRow, ...]
    ref: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    @property
    def hours(self) -> float:
        return round(sum(r.hours for r in self.rows), 2)

    @property
    def total(self) -> Optional[float]:
        amounts = [r.amount for r in self.rows]
        return None if None in amounts else round(sum(a for a in amounts if a is not None), 2)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "at": self.at, "to": self.to, "ref": self.ref,
            "customer": self.customer, "customer_name": self.customer_name,
            "from": self.date_from, "until": self.date_to,
            "rows": [r.as_dict() for r in self.rows],
        }


def _parse(row: Mapping[str, Any]) -> Invoiced:
    rows = tuple(
        InvoicedRow(
            project=str(r["project"]), day=date.fromisoformat(r["day"]).isoformat(), hours=float(r["hours"]),
            text=str(r.get("text") or ""), rate=None if r.get("rate") is None else float(r["rate"]),
            refs=tuple(str(ref) for ref in r.get("refs") or ()),
        )
        for r in row["rows"]
    )
    if row["to"] not in DESTINATIONS or not _ID_RE.fullmatch(row["id"]):
        raise ValueError("unknown record")
    return Invoiced(
        to=row["to"], ref=str(row.get("ref") or ""), customer=str(row["customer"]),
        customer_name=str(row.get("customer_name") or ""), date_from=str(row["from"]), date_to=str(row["until"]),
        rows=rows, id=row["id"], at=str(row["at"]),
    )


def invoiced_path(data_dir: Optional[Path] = None) -> Path:
    return (Path(data_dir) if data_dir is not None else gittan_data_dir()) / INVOICED_FILE


def _load_all(data_dir: Optional[Path]) -> Tuple[Dict[str, Invoiced], set[str]]:
    """Every record by id, and the ids taken back. A line that cannot be read stops everything:

    skipping it would put its hours on the next invoice too.
    """
    path = invoiced_path(data_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, set()
    except (OSError, UnicodeDecodeError) as exc:
        raise InvoicedTimeError(f"{path} could not be read ({exc}).") from None
    records: Dict[str, Invoiced] = {}
    undone: set[str] = set()
    for number, line in enumerate(raw.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if "undo" in row:
                undone.add(str(row["undo"]))
                continue
            record = _parse(row)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise InvoicedTimeError(
                f"{path} line {number} is unreadable ({exc}). Fix or remove it, so the same hours are not invoiced twice."
            ) from None
        records[record.id] = record
    return records, undone


def load_invoiced(data_dir: Optional[Path] = None) -> List[Invoiced]:
    """Records in force, oldest first. A project that was renamed answers to its name now,

    as approved hours do; otherwise a rename would make them look not invoiced.
    """
    from core.reported_time import renamed_projects

    records, undone = _load_all(data_dir)
    renamed = renamed_projects(invoiced_path(data_dir).parent.parent / "reported") if records else {}
    return [
        replace(r, rows=tuple(replace(row, project=renamed.get(row.project, row.project)) for row in r.rows))
        for r in records.values() if r.id not in undone
    ]


def recorded_refs(to: str, data_dir: Optional[Path] = None) -> set[str]:
    """Ids at a destination that have, or had, a record here. Their hours are followed row by row."""
    return {r.ref for r in _load_all(data_dir)[0].values() if r.to == to and r.ref}


def _append(payload: Mapping[str, Any], data_dir: Optional[Path]) -> None:
    path = invoiced_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"schema_version": SCHEMA_VERSION, **payload}, ensure_ascii=False) + "\n"
    # Customers, hours and prices: readable by this account only.
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "ab+") as handle:
        os.chmod(path, 0o600)
        if handle.seek(0, os.SEEK_END) > 0:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(line.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def record_invoiced(invoiced: Invoiced, data_dir: Optional[Path] = None) -> None:
    _append(invoiced.as_dict(), data_dir)


def undo_invoiced(record_id: str, data_dir: Optional[Path] = None) -> bool:
    """Take a record back; False when there is none in force with that id."""
    if not any(r.id == record_id for r in load_invoiced(data_dir)):
        return False
    _append({"undo": record_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, data_dir)
    return True


def invoiced_hours(data_dir: Optional[Path] = None) -> Dict[Key, float]:
    totals: Dict[Key, float] = {}
    for record in load_invoiced(data_dir):
        for row in record.rows:
            key = (row.project, row.day)
            totals[key] = round(totals.get(key, 0.0) + row.hours, 2)
    return totals


def where_invoiced(
    start: str, end: str, projects: Optional[Iterable[str]] = None, data_dir: Optional[Path] = None
) -> List[str]:
    """What holds hours of these projects (all when None) in the period: "NoCFO draft 900 (2026-11-16 – 2026-11-22)"."""
    wanted = None if projects is None else set(projects)
    return [
        f"{f'NoCFO draft {r.ref}' if r.to == 'nocfo' else 'work report'} ({r.date_from} – {r.date_to})"
        for r in load_invoiced(data_dir)
        if any(start <= row.day <= end and (wanted is None or row.project in wanted) for row in r.rows)
    ]


def still_to_invoice(approved: Mapping[Key, float], invoiced: Mapping[Key, float]) -> Dict[Key, float]:
    """Approved hours that no invoice holds yet. A cent of an hour is rounding, not work."""
    out = {}
    for key, hours in approved.items():
        left = round(float(hours) - invoiced.get(key, 0.0), 2)
        if key not in invoiced:
            out[key] = hours
        elif left > 0.01:
            out[key] = left
    return out


def refs_by_project_day(records: Iterable[Any]) -> Dict[Key, Tuple[str, ...]]:
    """The blocks behind the approved hours of each project and day."""
    from core.reported_time import REPORTED_STATES, latest_by_id

    out: Dict[Key, set[str]] = {}
    for rec in latest_by_id(list(records)).values():
        if rec.state in REPORTED_STATES:
            out.setdefault((rec.project, rec.date), set()).update(rec.origin_ref)
    return {key: tuple(sorted(refs)) for key, refs in out.items()}


def customer_of(projects: Sequence[str], billing: Mapping[str, Any]) -> Tuple[str, str]:
    """``(slug, name)`` of the one customer these projects are billed to, or empty strings."""
    keys = {(billing.get("projectToCustomer") or {}).get(p) for p in projects}
    found = [c for c in billing.get("customers") or [] if keys & set(c.get("customer_keys") or [])]
    if len(found) != 1:
        return "", ""
    return str(found[0].get("slug") or ""), str(found[0].get("display_name") or found[0].get("slug") or "")
