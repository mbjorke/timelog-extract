"""Time at the computer that no report session covers.

Compares what ActivityWatch saw with the sessions Gittan built from everything
else, and lists the stretches in between with the apps and window titles that were
in front. It is a list to look through, for work that leaves no log of its own
(writing, spreadsheets, admin). It never changes hours, projects or billing.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from core.activitywatch import (
    ACTIVITYWATCH_SOURCE,
    ActivitySegment,
    ActivityWatchResult,
    Interval,
    activity_seconds_by_day,
    merge_intervals,
    subtract_intervals,
)

#: A pause this short does not split a block in two.
BRIDGE_PAUSE = timedelta(minutes=5)
#: Shorter blocks count in the total but are not listed.
MIN_BLOCK_SECONDS = 10 * 60
_TOP = 3


@dataclass
class ActivityBlock:
    """One stretch outside every session, on one local day."""

    day: str
    start: datetime
    end: datetime
    active_seconds: float
    apps: List[tuple[str, float]] = field(default_factory=list)
    titles: List[tuple[str, float]] = field(default_factory=list)


@dataclass
class ActivityGapReport:
    available: bool = False
    hours_by_day: Dict[str, float] = field(default_factory=dict)
    uncovered_hours: float = 0.0
    blocks: List[ActivityBlock] = field(default_factory=list)

    @property
    def total_hours(self) -> float:
        return sum(self.hours_by_day.values())

    def to_dict(self) -> Dict[str, Any]:
        def ranked(rows: List[tuple[str, float]], key: str) -> list[dict]:
            return [{key: name, "minutes": round(sec / 60, 1)} for name, sec in rows]

        return {
            "source": ACTIVITYWATCH_SOURCE,
            "label": "activity_gaps",
            "hours_by_day": {d: round(h, 6) for d, h in sorted(self.hours_by_day.items())},
            "total_hours": round(self.total_hours, 6),
            "uncovered_hours": round(self.uncovered_hours, 6),
            "blocks": [
                {
                    "day": b.day,
                    "start": b.start.isoformat(),
                    "end": b.end.isoformat(),
                    "active_minutes": round(b.active_seconds / 60, 1),
                    "apps": ranked(b.apps, "app"),
                    "titles": ranked(b.titles, "title"),
                }
                for b in self.blocks
            ],
            "note": (
                "Time at the computer outside every session. For review only: not "
                "in observed hours, not attributed to a project and not billable."
            ),
        }


def session_intervals(
    overall_days: Dict[str, Any], session_hours_fn: Callable[[List[dict], datetime, datetime], float]
) -> list[Interval]:
    """Session bounds, at least as long as the hours the report counts for them."""
    out: list[Interval] = []
    for payload in overall_days.values():
        for session in payload.get("sessions") or []:
            start, end, events = session[:3]
            counted = timedelta(hours=session_hours_fn(events, start, end))
            out.append((start, max(end, start + counted)))
    return merge_intervals(out)


def _top(weights: Dict[str, float]) -> list[tuple[str, float]]:
    return sorted(weights.items(), key=lambda row: (-row[1], row[0].lower()))[:_TOP]


def _block(day: str, parts: List[ActivitySegment]) -> ActivityBlock:
    apps: Dict[str, float] = defaultdict(float)
    titles: Dict[str, float] = defaultdict(float)
    active = 0.0
    for part in parts:
        seconds = (part.end - part.start).total_seconds()
        active += seconds
        if part.app:
            apps[part.app] += seconds
        if part.title:
            titles[part.title] += seconds
    return ActivityBlock(day, parts[0].start, parts[-1].end, active, _top(apps), _top(titles))


def _split_at_midnight(segments: Iterable[ActivitySegment], local_tz: Any):
    for seg in segments:
        start, end = seg.start.astimezone(local_tz), seg.end.astimezone(local_tz)
        while start < end:
            midnight = (start + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            stop = min(end, midnight)
            yield ActivitySegment(start, stop, seg.app, seg.title)
            start = stop


def find_activity_gaps(
    activity: Optional[ActivityWatchResult], sessions: list[Interval], *, local_tz: Any
) -> ActivityGapReport:
    """Blocks of active time outside ``sessions`` (merged intervals)."""
    if activity is None or not activity.spans:
        return ActivityGapReport()
    left = [
        ActivitySegment(start, end, seg.app, seg.title)
        for seg in activity.segments
        for start, end in subtract_intervals(seg.start, seg.end, sessions)
    ]
    blocks: List[ActivityBlock] = []
    current: List[ActivitySegment] = []
    for part in _split_at_midnight(left, local_tz):
        if current:
            previous = current[-1].end
            same_block = (
                part.start.date() == current[0].start.date()
                and part.start - previous <= BRIDGE_PAUSE
                # A session in the pause ends the block; two sides of it are two gaps.
                and (
                    part.start <= previous
                    or subtract_intervals(previous, part.start, sessions) == [(previous, part.start)]
                )
            )
            if not same_block:
                blocks.append(_block(current[0].start.date().isoformat(), current))
                current = []
        current.append(part)
    if current:
        blocks.append(_block(current[0].start.date().isoformat(), current))
    return ActivityGapReport(
        available=True,
        hours_by_day={
            day: seconds / 3600.0
            for day, seconds in activity_seconds_by_day(activity.spans, local_tz).items()
        },
        uncovered_hours=sum(b.active_seconds for b in blocks) / 3600.0,
        blocks=[b for b in blocks if b.active_seconds >= MIN_BLOCK_SECONDS],
    )
