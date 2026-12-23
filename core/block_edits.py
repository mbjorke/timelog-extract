"""Corrections to one block of observed time: when it started and ended, and its invoice text.

Gittan proposes a block per session. The person who did the work knows better
when the call really started, or what to write on the invoice. A correction is
about *that block*, so it is stored next to the evidence and never changes it:

    {"schema_version": 1, "captured_at": "…", "ref": "2026-12-01T0905",
     "start": "09:00", "end": "11:30", "text": "Search page", "via": "hive"}

``ref`` is the observed start (``YYYY-MM-DDTHHMM``), the same provenance ref that
confirmed hours carry in ``origin_ref`` (``core/reported_sync.py``). ``start`` /
``end`` / ``text`` are ``null`` when that part was not corrected. ``customer`` is
the customer key the text was written for, or ``null`` when that is not known: a
project can move to another customer later, and the text must not move with it.

Append-only JSONL at ``~/.gittan/block-edits.jsonl``. The latest record for a ref
wins; a record with nothing corrected undoes the earlier ones.

Hours on an invoice still come from confirmed ``reported_time``. The web view
confirms the corrected hours there; this store keeps the clock times and the text.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

from core.config import gittan_data_dir

if TYPE_CHECKING:
    from core.reported_time import ReportedTimeRecord

_LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BLOCK_EDITS_FILE = "block-edits.jsonl"
MAX_TEXT = 200
_REF_RE = re.compile(r"(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3])[0-5]\d")
_CLOCK_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


@dataclass(frozen=True)
class BlockEdit:
    ref: str
    start: Optional[str] = None
    end: Optional[str] = None
    text: Optional[str] = None
    customer: Optional[str] = None

    def __post_init__(self) -> None:
        match = _REF_RE.fullmatch(self.ref) if isinstance(self.ref, str) else None
        if not match:
            raise ValueError("ref must be YYYY-MM-DDTHHMM")
        try:
            date.fromisoformat(match.group(1))
        except ValueError:
            raise ValueError("ref must be YYYY-MM-DDTHHMM") from None
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end must be given together")
        if self.start is not None and self.end is not None:
            for value in (self.start, self.end):
                if not isinstance(value, str) or not _CLOCK_RE.fullmatch(value):
                    raise ValueError("start and end must be HH:MM")
            if self.start >= self.end:
                raise ValueError("start must be before end")
        if self.text is not None:
            if not isinstance(self.text, str) or re.search(r"[\0\r\n\t]", self.text):
                raise ValueError("text must be a single line")
            if not 1 <= len(self.text) <= MAX_TEXT or self.text != self.text.strip():
                raise ValueError(f"text must be 1-{MAX_TEXT} characters without spaces around it")
            try:
                self.text.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("text must be valid UTF-8") from None

    @property
    def day(self) -> str:
        return self.ref[:10]

    @property
    def empty(self) -> bool:
        return self.start is None and self.text is None


def block_edits_path(data_dir: Optional[Path] = None) -> Path:
    return (Path(data_dir) if data_dir is not None else gittan_data_dir()) / BLOCK_EDITS_FILE


def append_block_edits(edits: Sequence[BlockEdit], *, via: str = "hive", data_dir: Optional[Path] = None) -> None:
    if not edits:
        return
    path = block_edits_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "captured_at": stamp,
                "ref": e.ref,
                "start": e.start,
                "end": e.end,
                "text": e.text,
                "customer": e.customer,
                "via": via,
            },
            ensure_ascii=False,
        )
        for e in edits
    ]
    # Customer names and hours: readable by this account only, also when the file is older.
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "ab+") as handle:
        os.chmod(path, 0o600)
        # A line cut off by a crash must not swallow the next one.
        if handle.seek(0, os.SEEK_END) > 0:
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(("\n".join(lines) + "\n").encode("utf-8"))


def load_block_edits(data_dir: Optional[Path] = None, *, strict: bool = False) -> Dict[str, BlockEdit]:
    """Corrections in force, by ref. Unreadable lines are skipped, never raised.

    A file that cannot be read counts as empty, unless ``strict``: use that before
    writing a record that carries over what the earlier ones said.
    """
    path = block_edits_path(data_dir)
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        if strict:
            raise
        _LOGGER.warning("Could not read %s: %s", path, exc)
        return {}
    latest: Dict[str, BlockEdit] = {}
    for line in raw.split("\n"):  # splitlines() would also break on U+2028 inside a text
        if not line.strip():
            continue
        try:
            row: Any = json.loads(line)
            edit = BlockEdit(row["ref"], row.get("start"), row.get("end"), row.get("text"))
            if edit.text and isinstance(row.get("customer"), str):
                edit = replace(edit, customer=row["customer"])
        except (ValueError, KeyError, TypeError, AttributeError):
            _LOGGER.warning("Skipping unreadable line in %s", path.name)
            continue
        latest[edit.ref] = edit
    return {ref: edit for ref, edit in latest.items() if not edit.empty}


def _ref_projects(records: Sequence["ReportedTimeRecord"]) -> Dict[str, set[str]]:
    """The projects whose confirmed time names each block."""
    from core.reported_time import REPORTED_STATES, latest_by_id

    out: Dict[str, set[str]] = {}
    for rec in latest_by_id(list(records)).values():
        if rec.state in REPORTED_STATES:
            for ref in rec.origin_ref:
                out.setdefault(ref, set()).add(rec.project)
    return out


def with_customers(
    edits: Sequence[BlockEdit], project_to_customer: Mapping[str, str], *, data_dir: Optional[Path] = None
) -> List[BlockEdit]:
    """``edits`` with the customer each text is written for, from the confirmed time it covers.

    A text that is saved again unchanged keeps the customer it had, also when its
    project has moved since. Unknown, or shared by two projects: no customer.
    """
    from core.reported_time import load_records

    if not any(e.text for e in edits):
        return list(edits)
    now = load_block_edits(data_dir, strict=True)
    projects = _ref_projects(load_records(data_dir=data_dir))
    out = []
    for edit in edits:
        before = now.get(edit.ref)
        customer = None
        if edit.text and before is not None and before.text == edit.text and before.customer:
            customer = before.customer
        elif edit.text and len(projects.get(edit.ref, ())) == 1:
            customer = project_to_customer.get(next(iter(projects[edit.ref])))
        out.append(replace(edit, customer=customer or None))
    return out


def invoice_texts(
    data_dir: Optional[Path] = None,
    *,
    records: Optional[Sequence["ReportedTimeRecord"]] = None,
    written_for: Optional[Collection[str]] = None,
) -> Dict[Tuple[str, str], str]:
    """Invoice text per ``(project, day)`` of confirmed time, for days where someone wrote one.

    One invoice row covers a project's whole day, so texts from several blocks are
    joined. When only some of them have a text the project name stays in front, so
    the row does not claim that all its hours were that one thing.

    A ref names a start minute, so two projects can share one. Then nobody can tell
    whose text it is, and it stays off both rows rather than reach the wrong customer.

    Pass the ``records`` the hours came from, so text and hours describe the same moment.
    ``written_for`` keeps only texts written for one of those customer keys.
    """
    from core.reported_time import REPORTED_STATES, latest_by_id, load_records

    edits = load_block_edits(data_dir)
    if written_for is not None:
        edits = {ref: e for ref, e in edits.items() if e.customer in written_for}
    if not any(e.text for e in edits.values()):
        return {}
    records = load_records(data_dir=data_dir) if records is None else list(records)
    refs: Dict[Tuple[str, str], List[str]] = {}
    uncovered: set[Tuple[str, str]] = set()
    for rec in latest_by_id(records).values():
        if rec.state not in REPORTED_STATES:
            continue
        key = (rec.project, rec.date)
        if not rec.origin_ref:
            uncovered.add(key)  # manual time has no block to carry a text
        refs.setdefault(key, []).extend(rec.origin_ref)
    owners = _ref_projects(records)
    out: Dict[Tuple[str, str], str] = {}
    for key, own in refs.items():
        written = [edits[r].text if r in edits and len(owners[r]) == 1 else None for r in sorted(set(own))]
        texts = list(dict.fromkeys(t for t in written if t))
        if not texts:
            continue
        joined = ", ".join(texts)
        out[key] = f"{key[0]}: {joined}" if None in written or key in uncovered else joined
    return out
