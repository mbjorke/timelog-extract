"""What the MCP tools know: periods, names, and observed days with their approval state.

Hours come from the same report ``gittan serve`` hands to the web view, and a
session counts for its lead project the way the web view shows it. A number in
the chat is therefore the number on screen, and approving it in either place
means the same thing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from core.mcp_protocol import ToolError
from core.reported_time import REPORTED_STATES, ReportedTimeRecord
from core.sources import AI_SOURCES

UNCATEGORIZED = "Uncategorized"
MAX_DAYS = 92
MAX_TITLES = 8
# A day that grew by more than this since the person answered is asked about again.
GROWTH_HOURS = 0.1
# Whose labels name the work. Ordinary Cursor chats are not in AI_SOURCES, which is about session length.
TITLED_SOURCES = AI_SOURCES | {"Cursor"}
_DAY = r"\d{4}-\d{2}-\d{2}"
PERIOD_HELP = (
    "today, yesterday, this week, last week, this month, last month, "
    "2026-11 (a month), 2026-11-20 (a day) or 2026-11-01..2026-11-15"
)


def today() -> date:
    return datetime.now().astimezone().date()


def _month(first: date) -> Tuple[date, date]:
    following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, following - timedelta(days=1)


def parse_period(value: Any, *, now: Optional[date] = None) -> Tuple[str, str]:
    """``(from, to)`` as ``YYYY-MM-DD``. Weeks start on Monday; nothing reaches past today."""
    now = now or today()
    text = " ".join(str(value or "").lower().split())
    monday = now - timedelta(days=now.weekday())
    named = {
        "today": (now, now),
        "yesterday": (now - timedelta(days=1),) * 2,
        "this week": (monday, now),
        "last week": (monday - timedelta(days=7), monday - timedelta(days=1)),
        "this month": (now.replace(day=1), now),
        "last month": _month((now.replace(day=1) - timedelta(days=1)).replace(day=1)),
    }
    try:
        if text in named:
            start, end = named[text]
        elif re.fullmatch(r"\d{4}-\d{2}", text):
            start, end = _month(date.fromisoformat(text + "-01"))
        elif re.fullmatch(_DAY, text):
            start = end = date.fromisoformat(text)
        elif re.fullmatch(rf"{_DAY}\s?\.\.\s?{_DAY}", text):
            start, end = (date.fromisoformat(part.strip()) for part in text.split(".."))
        else:
            raise ValueError
    except ValueError:
        raise ToolError(f"period {value!r} is not understood. Use {PERIOD_HELP}. Today is {now}.") from None
    if start > end:
        raise ToolError("the period starts after it ends")
    if start > now:
        raise ToolError(f"the period has not started yet. Today is {now}.")
    end = min(end, now)
    if (end - start).days >= MAX_DAYS:
        raise ToolError(f"a period can be at most {MAX_DAYS} days; ask for it in parts")
    return start.isoformat(), end.isoformat()


@dataclass
class Directory:
    """Projects and the customers they bill to, by the names a person would say."""

    projects: Dict[str, str]  # project -> customer key ("" when none is set)
    labels: Dict[str, str]  # customer key -> display name
    invoiced: Dict[str, List[str]] = field(default_factory=dict)  # customer key -> invoiced periods
    groups: List[Set[str]] = field(default_factory=list)  # the keys of each customer; two may share a name

    @classmethod
    def from_billing(cls, billing: Dict[str, Any], projects: Iterable[str]) -> "Directory":
        customer_of = billing.get("projectToCustomer") or {}
        labels: Dict[str, str] = {}
        invoiced: Dict[str, List[str]] = {}
        groups: List[Set[str]] = []
        for customer in billing.get("customers") or []:
            groups.append(set(customer.get("customer_keys") or []))
            for key in customer.get("customer_keys") or []:
                labels[key] = customer.get("display_name") or key
                invoiced[key] = [str(p) for p in customer.get("invoiced_periods") or []]
        return cls({name: str(customer_of.get(name) or "") for name in projects}, labels, invoiced, groups)

    def customer(self, project: str) -> Optional[str]:
        key = self.projects.get(project, "")
        return (self.labels.get(key) or key) or None

    def _customer_keys(self, want: str) -> Set[str]:
        """Every key of the customer with this key or name; a key is exact, so it goes before a name."""
        used = {key for key in self.projects.values() if key}
        found = {key for key in used if key.casefold() == want}
        for group in self.groups:
            if any(key.casefold() == want for key in group):
                found |= group
        if found:
            return found
        named = [g & used for g in self.groups if g & used and any(self.labels[key].casefold() == want for key in g)]
        if len(named) > 1:
            raise ToolError(
                f"{want!r} is the name of more than one customer. Ask the person which one they mean.",
                candidates=sorted(min(group) for group in named),
            )
        return named[0] if named else set()

    def find(self, name: str) -> List[str]:
        """The projects meant by a customer or project name.

        A customer wins over a project of the same name, because its answer
        includes that project. Part of a name is enough when only one fits.
        """
        want = str(name).strip().casefold()
        if not want:
            raise ToolError("name is empty")
        keys = self._customer_keys(want)
        for hits in (
            [p for p, key in self.projects.items() if key in keys],
            [p for p in self.projects if p.casefold() == want],
        ):
            if hits:
                return sorted(hits)
        near = sorted(
            p for p in self.projects if want in p.casefold() or want in (self.customer(p) or "").casefold()
        )
        if len(near) == 1:
            return near
        if near:
            raise ToolError(
                f"{name!r} fits more than one project. Ask the person which one they mean.",
                candidates=near,
            )
        raise ToolError(f"no project or customer is called {name!r}", known_projects=sorted(self.projects))


@dataclass
class Block:
    """One observed session: what the web view draws as one block."""

    day: str
    project: str
    hours: float
    ref: str
    titles: List[str] = field(default_factory=list)


def _lead_project(session: Dict[str, Any]) -> str:
    split = session.get("project_hours") or {}
    if split:
        return max(split, key=lambda name: split[name])
    projects = session.get("projects") or []
    return projects[0] if len(projects) == 1 else UNCATEGORIZED


def _titles(session: Dict[str, Any], project: str) -> List[str]:
    """What the AI chats and worklog lines in a session were called. No mail, calendar or web titles."""
    found: Dict[str, None] = {}
    for event in session.get("events") or []:
        if event.get("project") != project or event.get("source") not in TITLED_SOURCES:
            continue
        title = str((event.get("anchors") or {}).get("label") or "").strip()
        if title:
            found[title[:120]] = None
    return list(found)


def blocks_from_report(report: Dict[str, Any]) -> List[Block]:
    out: List[Block] = []
    for day, data in sorted((report.get("days") or {}).items()):
        for session in data.get("sessions") or []:
            hours = float(session.get("hours_estimated") or 0.0)
            if hours <= 0:
                continue
            project = _lead_project(session)
            clock = str(session.get("start_local") or "")[11:16].replace(":", "")
            ref = f"{day}T{clock}" if clock else str(session.get("id"))
            out.append(Block(day, project, hours, ref, _titles(session, project)))
    return out


@dataclass
class ProjectDay:
    project: str
    day: str
    hours: float
    refs: List[str]
    titles: List[str]
    approved_hours: float = 0.0
    state: str = "waiting"  # waiting | approved | partly_approved | left_out

    @property
    def handle(self) -> str:
        """Names this row and the hours it had when it was shown (the CLI's ``--item`` form)."""
        return f"{self.project}@{self.day}={self.hours:.2f}"


def _grew(row: ProjectDay, seen: float) -> bool:
    return row.hours - seen > GROWTH_HOURS


def project_days(blocks: Sequence[Block], latest: Iterable[ReportedTimeRecord]) -> List[ProjectDay]:
    """One row per project and day, with how far its approval has come."""
    grouped: Dict[Tuple[str, str], List[Block]] = {}
    for block in blocks:
        grouped.setdefault((block.day, block.project), []).append(block)
    records: Dict[Tuple[str, str], List[ReportedTimeRecord]] = {}
    for rec in latest:
        if rec.source == "session":
            records.setdefault((rec.date, rec.project), []).append(rec)
    out = []
    for (day, project), own in sorted(grouped.items()):
        row = ProjectDay(
            project,
            day,
            round(sum(b.hours for b in own), 2),
            sorted({b.ref for b in own}),
            list(dict.fromkeys(t for b in own for t in b.titles))[:MAX_TITLES],
        )
        if row.hours <= 0:
            continue
        theirs = records.get((day, project), [])
        active = [r for r in theirs if r.state in REPORTED_STATES]
        if active:
            row.approved_hours = round(sum(float(r.hours) for r in active), 2)
            covered: Set[str] = {ref for r in active for ref in r.origin_ref}
            # No shared ref: the evidence was regrouped since. The approval still stands for the day.
            regrouped = not covered & set(row.refs)
            # What was observed when they answered: a block can go on after that, under the same ref.
            seen = sum(float(r.hours if r.edited_from_hours is None else r.edited_from_hours) for r in active)
            complete = (regrouped or set(row.refs) <= covered) and not _grew(row, seen)
            row.state = "approved" if complete else "partly_approved"
        elif any(
            r.state == "dismissed" and set(row.refs) <= set(r.origin_ref) and not _grew(row, float(r.hours))
            for r in theirs
        ):
            row.state = "left_out"
        out.append(row)
    return out


def report_command(projects_config: Path, data_dir: Path, start: str, end: str) -> List[str]:
    from core.bridge_sync import resolve_calendar_names
    from core.local_bridge import report_args

    args = report_args({"from": start, "to": end}, calendar_names=resolve_calendar_names(projects_config, data_dir))
    return [args[0], "--projects-config", str(projects_config), *args[1:]]


def load_report(
    runner: Any, projects_config: Path, data_dir: Path, start: str, end: str, *, fresh: bool = False
) -> Dict[str, Any]:
    """The report the web view would get for these days.

    Questions reuse it for a while within one chat; ``fresh`` reads the sources again.
    """
    from core import bridge_report_cache as cache

    args = report_command(projects_config, data_dir, start, end)
    # No data_dir: a chat's odd periods must not push the web view's own report off the disk.
    fetch = cache.fresh_report if fresh else cache.cached_report
    answer = fetch(runner, None, args, default_range=False)
    try:
        report = json.loads(answer.output) if answer.ok else None
    except ValueError:
        report = None
    if not isinstance(report, dict):
        raise ToolError(f"Gittan could not read the hours: {answer.output[:300]}")
    return report
