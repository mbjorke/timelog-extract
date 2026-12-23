"""Bridge operation for `/__gittan/reported` (read and persist confirmed hours).

Confirmed hours live in the same append-only JSONL store that
``gittan reported review``, ``reported confirm``, and ``nocfo-invoice`` use
(``<gittan data dir>/reported/YYYY-MM.jsonl``).

Safety invariants:
- Manual time records (``source="manual"``) are never modified or dismissed by
  session approval toggles from the week UI.
- Per-issue session records (e.g. from ``reported review --git-repo``) are
  preserved when an approval write matches their summed day total, and
  restored with their original ``issue_key`` when reapproved after dismissal.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.reported_time import (
    REPORTED_STATES,
    ReportedTimeRecord,
    latest_by_id,
    load_records,
    update_records,
)

DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_REPORTED_ITEMS = 200
MAX_ORIGIN_REFS = 50


class BadRequest(ValueError):
    """The request body is not one this bridge accepts."""


def parse_day(value: object, label: str) -> str:
    if not isinstance(value, str) or not DAY_RE.fullmatch(value):
        raise BadRequest(f"{label} must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise BadRequest(f"{label} must be YYYY-MM-DD") from None
    return value


def parse_text(value: object, label: str) -> str:
    if not isinstance(value, str) or re.search(r"[\0\r\n\t]", value):
        raise BadRequest(f"{label} must be a single-line string")
    text = value.strip()
    if not text or len(text) > 200 or text.startswith("-"):
        raise BadRequest(f"{label} must be 1-200 characters and not start with '-'")
    return text


def parse_bool(body: dict, key: str, default: bool) -> bool:
    if key not in body or body[key] is None:
        return default
    value = body[key]
    if not isinstance(value, bool):
        raise BadRequest(f"{key} must be a boolean")
    return value


def _parse_hours(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadRequest(f"{label} must be a finite number")
    if isinstance(value, int):
        if not 0 < value <= 24:
            raise BadRequest(f"{label} must be greater than 0 and at most 24")
        return float(value)
    if not math.isfinite(value):
        raise BadRequest(f"{label} must be a finite number")
    rounded = round(float(value), 2)
    if not 0 < rounded <= 24:
        raise BadRequest(f"{label} must be greater than 0 and at most 24")
    return rounded


def _parse_optional_range(body: dict) -> Tuple[Optional[str], Optional[str]]:
    raw_from = body.get("from")
    raw_to = body.get("to")
    if raw_from is None and raw_to is None:
        return None, None
    if raw_from is None or raw_to is None:
        raise BadRequest("from and to must be provided together")
    start = parse_day(raw_from, "from")
    end = parse_day(raw_to, "to")
    if start > end:
        raise BadRequest("from must be on or before to")
    return start, end


@dataclass(frozen=True)
class ReportedApprovalItem:
    project: str
    day: str
    approved: bool
    hours: Optional[float]
    observed_hours: Optional[float]
    origin_ref: List[str]


def parse_reported_items(raw: object) -> List[ReportedApprovalItem]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_REPORTED_ITEMS:
        raise BadRequest(f"items must be a list of 1-{MAX_REPORTED_ITEMS} entries")
    items: List[ReportedApprovalItem] = []
    seen_keys: set[Tuple[str, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise BadRequest("each item must be a JSON object")
        project = parse_text(entry.get("project"), "project")
        day = parse_day(entry.get("day"), "day")
        key = (project, day)
        if key in seen_keys:
            raise BadRequest(f"duplicate item for {project} on {day}")
        seen_keys.add(key)
        approved = parse_bool(entry, "approved", True)
        if approved:
            hours = _parse_hours(entry.get("hours"), "hours")
            raw_obs = entry.get("observedHours")
            observed = _parse_hours(raw_obs, "observedHours") if raw_obs is not None else None
            raw_refs = entry.get("originRef")
            if not isinstance(raw_refs, list) or not 1 <= len(raw_refs) <= MAX_ORIGIN_REFS:
                raise BadRequest(f"originRef must be a list of 1-{MAX_ORIGIN_REFS} strings")
            refs = sorted({parse_text(r, "originRef") for r in raw_refs})
            items.append(ReportedApprovalItem(project, day, True, hours, observed, refs))
        else:
            raw_hours = entry.get("hours")
            if raw_hours is not None:
                if isinstance(raw_hours, bool) or not isinstance(raw_hours, (int, float)) or raw_hours != 0:
                    raise BadRequest("dismissed item must omit hours or pass 0")
            items.append(ReportedApprovalItem(project, day, False, None, None, []))
    return items


def _serialize_record(rec: ReportedTimeRecord) -> Dict[str, Any]:
    return {
        "id": rec.id,
        "date": rec.date,
        "project": rec.project,
        "hours": round(float(rec.hours), 2),
        "source": rec.source,
        "state": rec.state,
        "origin_ref": list(rec.origin_ref),
        "note": rec.note,
        "edited_from_hours": rec.edited_from_hours,
        "confirmed_at": rec.confirmed_at,
        "issue_key": rec.issue_key,
    }


def _dismissed_copy(rec: ReportedTimeRecord) -> ReportedTimeRecord:
    return ReportedTimeRecord(
        date=rec.date,
        project=rec.project,
        hours=rec.hours,
        source=rec.source,
        state="dismissed",
        origin_ref=list(rec.origin_ref),
        note=rec.note,
        edited_from_hours=rec.edited_from_hours,
        issue_key=rec.issue_key,
        id=rec.id,
    )


def _restored_copy(rec: ReportedTimeRecord) -> ReportedTimeRecord:
    restored_state = "edited" if rec.edited_from_hours is not None else "confirmed"
    return ReportedTimeRecord(
        date=rec.date,
        project=rec.project,
        hours=rec.hours,
        source=rec.source,
        state=restored_state,
        origin_ref=list(rec.origin_ref),
        note=rec.note,
        edited_from_hours=rec.edited_from_hours,
        issue_key=rec.issue_key,
        id=rec.id,
    )


_EXACT_COVER_STEP_LIMIT = 2000


def _matching_dismissed_issue_records(
    latest: Dict[str, ReportedTimeRecord],
    item: ReportedApprovalItem,
) -> List[ReportedTimeRecord]:
    """Return dismissed per-issue session records matching an approval, if any.

    Finds a unique non-overlapping set of dismissed session records for
    ``(project, day)`` — including at least one with an ``issue_key`` — that
    covers ``item.origin_ref`` and sums to ``item.hours``. Raises ``BadRequest``
    when multiple dismissed per-issue combinations match ambiguously so issue
    links are neither guessed nor silently dropped.
    """
    assert item.hours is not None
    item_refs = set(item.origin_ref)
    target_cents = round(item.hours * 100)
    dismissed_candidates = sorted(
        (
            rec
            for rec in latest.values()
            if rec.project == item.project
            and rec.date == item.day
            and rec.source == "session"
            and rec.state == "dismissed"
            and rec.origin_ref
            and set(rec.origin_ref).issubset(item_refs)
            and round(float(rec.hours) * 100) > 0
        ),
        key=lambda r: (r.issue_key or "", r.id),
    )
    issue_only = [rec for rec in dismissed_candidates if rec.issue_key]
    if not issue_only:
        return []

    cand_info = [
        (rec, frozenset(rec.origin_ref), round(float(rec.hours) * 100))
        for rec in dismissed_candidates
    ]
    by_ref: Dict[str, List[int]] = {ref: [] for ref in item.origin_ref}
    for idx, (_rec, refs, _cents) in enumerate(cand_info):
        for ref in refs:
            by_ref[ref].append(idx)

    matches: List[List[ReportedTimeRecord]] = []
    steps = 0
    truncated = False

    def search(
        uncovered: frozenset[str],
        remaining_cents: int,
        chosen: List[ReportedTimeRecord],
        has_issue: bool,
    ) -> None:
        nonlocal steps, truncated
        if len(matches) >= 2 or truncated:
            return
        if not uncovered:
            if remaining_cents == 0 and has_issue:
                matches.append(sorted(chosen, key=lambda r: (r.issue_key or "", r.id)))
            return
        if remaining_cents <= 0:
            return
        steps += 1
        if steps > _EXACT_COVER_STEP_LIMIT:
            truncated = True
            return
        best_options: Optional[List[int]] = None
        for ref in sorted(uncovered):
            options = [
                idx
                for idx in by_ref[ref]
                if cand_info[idx][1].issubset(uncovered) and cand_info[idx][2] <= remaining_cents
            ]
            if not options:
                return
            if best_options is None or len(options) < len(best_options):
                best_options = options
                if len(best_options) == 1:
                    break
        assert best_options is not None
        for idx in best_options:
            rec, refs, cents = cand_info[idx]
            chosen.append(rec)
            search(uncovered - refs, remaining_cents - cents, chosen, has_issue or bool(rec.issue_key))
            chosen.pop()
            if len(matches) >= 2 or truncated:
                return

    search(frozenset(item_refs), target_cents, [], False)

    if truncated or len(matches) > 1:
        conflict_keys = sorted({
            rec.issue_key
            for group in (matches or [issue_only])
            for rec in group
            if rec.issue_key
        })
        raise BadRequest(
            f"Cannot reapprove {item.project} on {item.day} here because multiple dismissed per-issue "
            f"approvals match ({', '.join(conflict_keys)}); restore it with `gittan reported review`."
        )
    if len(matches) == 1:
        return matches[0]

    # Shared-origin-ref split fallback: distinct issue keys sharing the full day's refs.
    if len({rec.issue_key for rec in issue_only}) == len(issue_only):
        union_refs = sorted({ref for rec in issue_only for ref in rec.origin_ref})
        group_cents = round(sum(float(rec.hours) for rec in issue_only) * 100)
        if union_refs == item.origin_ref and group_cents == target_cents:
            return issue_only
    return []


def _read_reported_snapshot(
    data_dir: Optional[Path],
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> Dict[str, Any]:
    latest = latest_by_id(load_records(data_dir=data_dir)).values()
    active = [
        rec
        for rec in latest
        if rec.state in REPORTED_STATES
        and (date_from is None or rec.date >= date_from)
        and (date_to is None or rec.date <= date_to)
    ]
    active.sort(key=lambda r: (r.date, r.project, r.id))
    totals_map: Dict[Tuple[str, str], float] = {}
    for rec in active:
        key = (rec.project, rec.date)
        totals_map[key] = round(totals_map.get(key, 0.0) + float(rec.hours), 2)
    totals = [
        {"project": project, "day": day, "hours": hours}
        for (project, day), hours in sorted(totals_map.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ]
    return {
        "records": [_serialize_record(rec) for rec in active],
        "totals": totals,
    }


def reported_show(body: dict, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    start, end = _parse_optional_range(body)
    return {"ok": True, "data": _read_reported_snapshot(data_dir, start, end), "output": ""}


def plan_reported(
    items: List[ReportedApprovalItem], latest: Dict[str, ReportedTimeRecord]
) -> Tuple[List[ReportedTimeRecord], Dict[str, int]]:
    """The records that would make ``items`` true, and how many of each kind. Writes nothing.

    ``latest`` (the current record per id) is updated as if they were written.
    Raises ``BadRequest`` for the first item that cannot be done.
    """
    confirmed = edited = dismissed = already = 0
    planned: List[ReportedTimeRecord] = []

    for item in items:
        active_sessions = [
            rec
            for rec in latest.values()
            if rec.project == item.project
            and rec.date == item.day
            and rec.source == "session"
            and rec.state in REPORTED_STATES
        ]
        issue_keys = sorted({r.issue_key for r in active_sessions if r.issue_key})
        if issue_keys:
            if item.approved:
                assert item.hours is not None
                existing_sum = round(sum(float(r.hours) for r in active_sessions), 2)
                if round(existing_sum * 100) == round(item.hours * 100):
                    already += 1
                    continue
            raise BadRequest(
                f"Cannot modify {item.project} on {item.day} here because it has per-issue approvals "
                f"({', '.join(issue_keys)}); edit it with `gittan reported review`."
            )

        if not item.approved:
            if not active_sessions:
                already += 1
                continue
            for rec in active_sessions:
                d_rec = _dismissed_copy(rec)
                planned.append(d_rec)
                latest[d_rec.id] = d_rec
                dismissed += 1
            continue

        assert item.hours is not None
        if item.observed_hours is not None and round(item.hours * 100) != round(item.observed_hours * 100):
            target_state = "edited"
            edited_from: Optional[float] = item.observed_hours
        else:
            target_state = "confirmed"
            edited_from = None

        if (
            len(active_sessions) == 1
            and active_sessions[0].issue_key is None
            and sorted(active_sessions[0].origin_ref) == item.origin_ref
            and round(float(active_sessions[0].hours) * 100) == round(item.hours * 100)
            and active_sessions[0].state == target_state
            and active_sessions[0].edited_from_hours == edited_from
        ):
            already += 1
            continue

        restored = _matching_dismissed_issue_records(latest, item)
        if restored:
            for rec in active_sessions:
                d_rec = _dismissed_copy(rec)
                planned.append(d_rec)
                latest[d_rec.id] = d_rec
            for rec in restored:
                r_rec = _restored_copy(rec)
                planned.append(r_rec)
                latest[r_rec.id] = r_rec
                if r_rec.state == "edited":
                    edited += 1
                else:
                    confirmed += 1
            continue

        new_rec = ReportedTimeRecord(
            date=item.day,
            project=item.project,
            hours=item.hours,
            source="session",
            state=target_state,
            origin_ref=list(item.origin_ref),
            edited_from_hours=edited_from,
        )
        for rec in active_sessions:
            if rec.id != new_rec.id:
                d_rec = _dismissed_copy(rec)
                planned.append(d_rec)
                latest[d_rec.id] = d_rec
        planned.append(new_rec)
        latest[new_rec.id] = new_rec
        if target_state == "edited":
            edited += 1
        else:
            confirmed += 1

    return planned, {"confirmed": confirmed, "edited": edited, "dismissed": dismissed, "already": already}


def reported_set(body: dict, data_dir: Optional[Path] = None) -> Tuple[Dict[str, Any], bool]:
    items = parse_reported_items(body.get("items"))
    dry_run = parse_bool(body, "dryRun", False)
    planned: List[ReportedTimeRecord] = []
    counts: Dict[str, int] = {}

    def plan(latest: Dict[str, ReportedTimeRecord]) -> List[ReportedTimeRecord]:
        nonlocal planned, counts
        planned, counts = plan_reported(items, latest)
        return planned

    if dry_run:
        plan(latest_by_id(load_records(data_dir=data_dir)))
    else:
        update_records(plan, data_dir=data_dir)
    written = len(planned)

    days = sorted(item.day for item in items)
    snapshot = _read_reported_snapshot(data_dir, days[0], days[-1])
    changed = (not dry_run) and written > 0
    return (
        {
            "ok": True,
            "data": {
                "dryRun": dry_run,
                **counts,
                "written": written,
                **snapshot,
            },
            "output": "",
        },
        changed,
    )
