"""Proportional project-hour allocation from mixed sessions."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any, Callable, Dict

from core.domain import compute_sessions
from core.events import event_anchors
from core.sources import AI_SOURCES, OPEN_CHAT_SOURCES, session_is_presence_signal_only

# Floor for Tier A (high-signal) sub-span claims in allocate_session_hours_by_project.
# Weights at/above this own wall-clock from their own events first; below this they
# only compete in the weighted remainder / span fallback. Raising a source across
# this line changes *who* gets hours, not the session total.
#
# Status: heuristic — not invoice-calibrated. Change only with a named fixture /
# operator day that shows the failure mode (see event_attribution_weight docstring).
_HIGH_SIGNAL_MIN_WEIGHT = 5.0
_BROWSER_TAB_SOURCES = frozenset({"Chrome", "WordPress", "Lovable (web)"})


def event_attribution_weight(event: dict) -> float:
    """Relative claim strength for splitting one session across projects.

    These numbers are **not hours** and do not change observed session totals.
    They only decide the share of an already-computed session duration.

    **Correctness status:** provisional heuristic, not a calibrated truth table.
    Ordering and the Tier A floor were chosen to fix a known failure mode
    (WordPress-heavy day diluted by Lovable desktop cache pings + Chrome weight 0;
    GH-338 / PR #337). They are **not** proven optimal across clients, and they
    are **not** invoice ground truth. Do not treat a higher weight as "more
    accurate hours." Re-tune only with a failing fixture or a named operator
    day; keep Lovable (desktop) strictly below ``_HIGH_SIGNAL_MIN_WEIGHT``.

    Allocation uses them in two ways (see ``allocate_session_hours_by_project``):

    1. **Tier A / high-signal** — weight >= ``_HIGH_SIGNAL_MIN_WEIGHT`` (5):
       that project's events may claim their own sub-span wall-clock first.
    2. **Weighted remainder** — positive weights below the floor compete
       proportionally for leftover time; weight 0 (generic Chrome) never claims.

    Current ladder (relative order matters more than absolute values):

    ======  =====================  ===========================================
    Weight  Sources                Role
    ======  =====================  ===========================================
    10      label anchor, worklog  Explicit operator intent
    5       GitHub                 Delivery evidence; at the high-signal floor
    4       Lovable (desktop)      Strong but not Tier A (idle Electron pings)
    3       WordPress, AI tools    Span-capable browser / agent context
    2       Lovable (web), other   Weaker browser signal than WP / desktop
    0       Chrome                 Project hint only; never owns duration
    ======  =====================  ===========================================
    """
    if str(event_anchors(event).get("label") or "").strip():
        return 10.0
    source = str(event.get("source") or "")
    if "worklog" in source.lower() or source == "TIMELOG.md":
        return 10.0
    if source == "GitHub":
        return 5.0
    if source == "Lovable (desktop)":
        return 4.0
    if source == "WordPress":
        return 3.0
    if source == "Lovable (web)":
        return 2.0
    if source in AI_SOURCES:
        return 3.0
    if source == "Chrome":
        return 0.0
    return 2.0


def _browser_attribution_key(event: dict) -> tuple[str, str]:
    """Dedupe key for browser tab churn within one session.

    Keep the full detail prefix (not a `` · `` lead split): that separator is
    GitHub-title specific and would collapse unrelated page titles.
    """
    project = str(event.get("project") or "").strip() or "Uncategorized"
    detail = str(event.get("detail") or "").strip().lower()
    return project, detail[:96]


def _event_local_ts(event: dict) -> datetime | None:
    ts = event.get("local_ts") or event.get("timestamp")
    return ts if isinstance(ts, datetime) else None


def _cap_allocation_to_session_hours(
    allocation: dict[str, float],
    session_hours: float,
) -> dict[str, float]:
    """Scale project chunks down when high-signal spans overlap in one session."""
    total = sum(allocation.values())
    if total <= 0 or session_hours <= 0 or total <= session_hours + 1e-9:
        return allocation
    scale = session_hours / total
    return {project: value * scale for project, value in allocation.items()}


def _subspan_hours_by_project(
    session_events: list,
    *,
    session_duration_hours_fn: Callable[..., float],
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int = 15,
    include_event: Callable[[dict], bool] | None = None,
) -> Dict[str, float]:
    """Sum per-project sub-session wall-clock from that project's events."""
    by_project: dict[str, list[dict]] = defaultdict(list)
    for event in session_events:
        if include_event is not None and not include_event(event):
            continue
        project = str(event.get("project") or "").strip() or "Uncategorized"
        by_project[project].append(event)

    out: dict[str, float] = {}
    for project, events in by_project.items():
        with_ts = [event for event in events if _event_local_ts(event) is not None]
        if not with_ts:
            continue
        project_hours = 0.0
        for start_ts, end_ts, chunk_events in compute_sessions(with_ts, gap_minutes=gap_minutes):
            project_hours += session_duration_hours_fn(
                chunk_events,
                start_ts,
                end_ts,
                min_session_minutes,
                min_session_passive_minutes,
                AI_SOURCES,
            )
        if project_hours > 0:
            out[project] = project_hours
    return out


def _high_signal_hours_by_project(
    session_events: list,
    *,
    session_duration_hours_fn: Callable[..., float],
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int = 15,
) -> Dict[str, float]:
    """Bill from worklog, GitHub, composer titles — not Chrome/WordPress tab churn."""
    return _subspan_hours_by_project(
        session_events,
        session_duration_hours_fn=session_duration_hours_fn,
        min_session_minutes=min_session_minutes,
        min_session_passive_minutes=min_session_passive_minutes,
        gap_minutes=gap_minutes,
        include_event=lambda event: event_attribution_weight(event) >= _HIGH_SIGNAL_MIN_WEIGHT,
    )


def _weighted_project_split(session_events: list, hours: float) -> Dict[str, float]:
    """Split hours by event attribution weights (browser tab churn deduped)."""
    weights: dict[str, float] = defaultdict(float)
    browser_seen: set[tuple[str, str]] = set()
    for event in session_events:
        project = str(event.get("project") or "").strip() or "Uncategorized"
        if str(event.get("source") or "") in _BROWSER_TAB_SOURCES:
            key = _browser_attribution_key(event)
            if key in browser_seen:
                continue
            browser_seen.add(key)
        weight = event_attribution_weight(event)
        if weight <= 0:
            continue
        weights[project] += weight
    total = sum(weights.values())
    if total <= 0:
        return {}
    return {project: hours * (weight / total) for project, weight in weights.items()}


def _span_project_split(
    session_events: list,
    hours: float,
    *,
    session_duration_hours_fn: Callable[..., float],
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int = 15,
) -> Dict[str, float]:
    """Allocate hours by per-project event sub-spans (includes WordPress/Chrome)."""
    spans = _subspan_hours_by_project(
        session_events,
        session_duration_hours_fn=session_duration_hours_fn,
        min_session_minutes=min_session_minutes,
        min_session_passive_minutes=min_session_passive_minutes,
        gap_minutes=gap_minutes,
        include_event=None,
    )
    if not spans:
        return {}
    capped = _cap_allocation_to_session_hours(spans, hours)
    allocated = sum(capped.values())
    if allocated <= 0:
        return {}
    if abs(allocated - hours) <= 1e-9:
        return capped
    # Scale up sparse floors so the remainder fills the parent session without
    # inventing projects that have no events.
    scale = hours / allocated
    return {project: value * scale for project, value in capped.items()}


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _interval_hours(intervals: list[tuple[datetime, datetime]]) -> float:
    return sum((end - start).total_seconds() for start, end in intervals) / 3600


def _allocate_with_explicit_blocks(
    session_events: list,
    hours: float,
    *,
    session_duration_hours_fn: Callable[..., float] | None,
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int,
) -> Dict[str, float]:
    """Explicit time blocks (``span_end``) own the time they cover.

    Each block's project keeps its covered time (overlapping blocks share the
    overlap, so claims never exceed the covered union). Events that fall inside
    any block get nothing extra; only events outside all blocks compete for the
    rest of the session.
    """
    from core.domain import event_end_ts

    by_project: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    all_blocks: list[tuple[datetime, datetime]] = []
    for event in session_events:
        if "span_end" not in event or _event_local_ts(event) is None:
            continue
        start = _event_local_ts(event)
        end = event_end_ts({**event, "local_ts": start})
        project = str(event.get("project") or "").strip() or "Uncategorized"
        by_project[project].append((start, end))
        all_blocks.append((start, end))

    covered = _merge_intervals(all_blocks)
    covered_hours = min(_interval_hours(covered), hours)
    claims = {p: _interval_hours(_merge_intervals(iv)) for p, iv in by_project.items()}
    claimed = _cap_allocation_to_session_hours(
        {p: h for p, h in claims.items() if h > 0}, covered_hours
    )

    def _inside_block(event: dict) -> bool:
        ts = _event_local_ts(event)
        return ts is not None and any(start <= ts <= end for start, end in covered)

    others = [e for e in session_events if "span_end" not in e and not _inside_block(e)]
    remainder = hours - sum(claimed.values())
    if remainder > 1e-9 and others:
        rest = allocate_session_hours_by_project(
            others,
            remainder,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        )
        for project, chunk in rest.items():
            claimed[project] = claimed.get(project, 0.0) + chunk
    leftover = hours - sum(claimed.values())
    if leftover > 1e-9 and claimed:
        # Session floor (e.g. a short block plus a point event inside it) with no
        # outside work to take it: keep project totals equal to the session.
        scale = hours / (hours - leftover)
        claimed = {project: value * scale for project, value in claimed.items()}
    return claimed


def _is_loose_chat(event: dict) -> bool:
    project = str(event.get("project") or "").strip() or "Uncategorized"
    return project == "Uncategorized" and event.get("source") in OPEN_CHAT_SOURCES


def _allocate_beside_loose_chats(placed: list, hours: float, **options) -> Dict[str, float]:
    """Give ``placed`` events the hours they would have had alone; the rest has no project.

    A chat without a project can make the session longer, but it neither takes a
    customer's time nor adds to it.
    """
    out: dict[str, float] = defaultdict(float)
    for start_ts, end_ts, events in compute_sessions(placed, gap_minutes=options["gap_minutes"]):
        alone = options["session_duration_hours_fn"](
            events,
            start_ts,
            end_ts,
            options["min_session_minutes"],
            options["min_session_passive_minutes"],
            AI_SOURCES,
        )
        for project, chunk in allocate_session_hours_by_project(events, alone, **options).items():
            out[project] += chunk
    capped = dict(_cap_allocation_to_session_hours(out, hours))
    rest = hours - sum(capped.values())
    if rest > 1e-9:
        capped["Uncategorized"] = capped.get("Uncategorized", 0.0) + rest
    return capped


def allocate_session_hours_by_project(
    session_events: list,
    hours: float,
    *,
    session_duration_hours_fn: Callable[..., float] | None = None,
    min_session_minutes: int = 15,
    min_session_passive_minutes: int = 5,
    gap_minutes: int = 15,
) -> Dict[str, float]:
    """Split session duration across projects; prefer high-signal spans when present.

    Explicit time blocks (events with ``span_end``, e.g. a time-report calendar)
    are allocated first: each block's project keeps the time it covers, and
    only the rest of the session is split among the other events.
    Chats without a project come last: see ``_allocate_beside_loose_chats``.
    """
    if hours <= 0 or not session_events:
        return {}

    if session_duration_hours_fn is not None:
        placed = [e for e in session_events if not _is_loose_chat(e) and _event_local_ts(e) is not None]
        if placed and any(map(_is_loose_chat, session_events)):
            return _allocate_beside_loose_chats(
                placed,
                hours,
                session_duration_hours_fn=session_duration_hours_fn,
                min_session_minutes=min_session_minutes,
                min_session_passive_minutes=min_session_passive_minutes,
                gap_minutes=gap_minutes,
            )

    if any("span_end" in e for e in session_events):
        return _allocate_with_explicit_blocks(
            session_events,
            hours,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        )

    def _remainder_split(remainder: float) -> Dict[str, float]:
        weighted = _weighted_project_split(session_events, remainder)
        if weighted:
            return weighted
        if session_duration_hours_fn is None:
            return {}
        return _span_project_split(
            session_events,
            remainder,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        )

    if session_duration_hours_fn is not None:
        high_signal = _high_signal_hours_by_project(
            session_events,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        )
        if high_signal:
            capped = _cap_allocation_to_session_hours(high_signal, hours)
            allocated = sum(capped.values())
            if allocated < hours - 1e-9:
                for project, chunk in _remainder_split(hours - allocated).items():
                    capped[project] = capped.get(project, 0.0) + chunk
            return capped

        # No high-signal: prefer per-project event sub-spans (WordPress/Chrome can own time).
        span_split = _span_project_split(
            session_events,
            hours,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        )
        if span_split:
            return span_split

    weighted = _weighted_project_split(session_events, hours)
    if weighted:
        return weighted
    # Last resort: equal split only when every event has weight 0 and span math
    # could not run (no duration fn / no timestamps).
    projects = sorted({str(e.get("project") or "Uncategorized") for e in session_events})
    share = hours / len(projects) if projects else hours
    return {name: share for name in projects}


def build_project_reports_from_sessions(
    overall_days: Dict[str, Any],
    *,
    session_duration_hours_fn: Callable[..., float],
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int = 15,
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """Derive per-project daily hours from overall sessions (no double-counting)."""
    reports: dict[str, dict[str, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: {"hours": 0.0})
    )
    for day, payload in overall_days.items():
        for s_tuple in payload.get("sessions", []):
            start_ts, end_ts, session_events = s_tuple[:3]
            attendance = s_tuple[3] if len(s_tuple) > 3 else "attended"
            hours = session_duration_hours_fn(
                session_events,
                start_ts,
                end_ts,
                min_session_minutes,
                min_session_passive_minutes,
                AI_SOURCES,
            )
            for project, chunk in allocate_session_hours_by_project(
                session_events,
                hours,
                session_duration_hours_fn=session_duration_hours_fn,
                min_session_minutes=min_session_minutes,
                min_session_passive_minutes=min_session_passive_minutes,
                gap_minutes=gap_minutes,
            ).items():
                reports[project][day]["hours"] += chunk
                if attendance == "attended":
                    reports[project][day]["attended_hours"] = reports[project][day].get("attended_hours", 0.0) + chunk
                elif attendance == "agent":
                    reports[project][day]["agent_hours"] = reports[project][day].get("agent_hours", 0.0) + chunk
                elif attendance == "mixed":
                    reports[project][day]["mixed_hours"] = reports[project][day].get("mixed_hours", 0.0) + chunk
                if session_is_presence_signal_only(session_events):
                    reports[project][day]["presence_hours"] = (
                        reports[project][day].get("presence_hours", 0.0) + chunk
                    )
    return {project: dict(days) for project, days in reports.items()}


def count_project_sessions_from_overall_days(
    overall_days: Dict[str, Any],
) -> Dict[str, int]:
    """Count sessions per project from overall timeline (hours-only project_reports safe)."""
    counts: dict[str, int] = defaultdict(int)
    for day_data in overall_days.values():
        for session in day_data.get("sessions", []):
            if not isinstance(session, (list, tuple)) or len(session) < 3:
                continue
            session_events = session[2]
            projects = {
                str(event.get("project") or "").strip() or "Uncategorized"
                for event in session_events
            }
            for project in projects:
                counts[project] += 1
    return dict(counts)


def fold_authorship_brackets_into_presence(
    project_reports: Dict[str, Dict[str, Dict[str, float]]],
    overall_days: Dict[str, Any],
    bracketed_sessions: list,
    *,
    session_duration_hours_fn: Callable[..., float],
    min_session_minutes: int,
    min_session_passive_minutes: int,
    gap_minutes: int = 15,
) -> None:
    """Add authorship-session bracketed hours into project presence_hours (GH-327).

    Presence-only sessions already land in ``presence_hours`` via
    ``build_project_reports_from_sessions``. Authorship sessions only need the
    capped edge extension attributed as presence.

    Bracketed amount matches ``apply_presence_bracketing``: floored
    ``session_duration_hours(bracketed) - session_duration_hours(evidence)``,
    not raw lead+trail wall-clock (floors can collapse the delta to 0).
    """
    for meta in bracketed_sessions or []:
        day = meta.day
        idx = int(meta.session_index) - 1
        day_payload = overall_days.get(day) or {}
        sessions = list(day_payload.get("sessions") or [])
        if idx < 0 or idx >= len(sessions):
            continue
        s_tuple = sessions[idx]
        events = s_tuple[2]
        if session_is_presence_signal_only(events):
            continue
        bracketed_window_h = session_duration_hours_fn(
            events,
            meta.bracketed_start,
            meta.bracketed_end,
            min_session_minutes,
            min_session_passive_minutes,
            AI_SOURCES,
        )
        evidence_window_h = session_duration_hours_fn(
            events,
            meta.evidence_start,
            meta.evidence_end,
            min_session_minutes,
            min_session_passive_minutes,
            AI_SOURCES,
        )
        bracketed_h = max(0.0, float(bracketed_window_h) - float(evidence_window_h))
        if bracketed_h <= 0:
            continue
        for project, chunk in allocate_session_hours_by_project(
            events,
            bracketed_h,
            session_duration_hours_fn=session_duration_hours_fn,
            min_session_minutes=min_session_minutes,
            min_session_passive_minutes=min_session_passive_minutes,
            gap_minutes=gap_minutes,
        ).items():
            day_map = project_reports.setdefault(project, {}).setdefault(
                day, {"hours": 0.0}
            )
            day_map["presence_hours"] = float(day_map.get("presence_hours", 0.0)) + chunk
