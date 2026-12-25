"""Bridge route ``toggl-entries``: what a person already has in Toggl.

Hive lays these next to the hours Gittan found and shows only the work that is
missing in Toggl. Strictly read-only: one ``GET /me/time_entries``, never a write.

Toggl allows 30 requests an hour for a person's own entries, on every plan up to
Premium (https://support.toggl.com/api-webhook-limits), so an answer is kept in
memory for a while and a period inside one already read asks nothing. What the
person typed in an entry is left out of the answer: the comparison needs only
when, how long and for whom.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from time import monotonic
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError

from collectors import toggl
from core.bridge_reported import BadRequest, parse_day
from core.config import load_projects_config_payload
from core.connection_check import _get
from core.toggl_sync import GITTAN_TAG, build_project_id_map

KEEP_SECONDS = 600.0
# "Synka" pressed again and again must not use up the hour's requests.
REFRESH_SECONDS = 60.0
MAX_DAYS = 62  # a month on screen, with the weeks around it
QUOTA_PAUSE_SECONDS = 300.0
# Toggl is reported to stop at 1000 entries without saying so. A cut-off list would
# show logged work as missing, so a full one is read again in halves.
MAX_ENTRIES = 1000
# Toggl answers 400 "start_date must not be earlier than 2024-09-08" for days more than
# three months back (https://community.toggl.com/t/how-to-get-all-time-entries-from-the-api/486).
# Should the wording change, a refused period this old is still taken as too old.
SURELY_OLD_DAYS = 93

_LOCK = Lock()
_KEPT: Dict[str, Any] = {}


class TooOld(Exception):
    """Toggl does not hand out entries this far back. ``first`` is the first day it does, when known."""

    def __init__(self, first: Optional[date]):
        super().__init__(f"Toggl hands out entries from {first or 'about three months back'}")
        self.first = first

    def answer(self) -> Dict[str, Any]:
        return _fail("too_old", **({"availableFrom": self.first.isoformat()} if self.first else {}))


def clear_toggl_cache() -> None:
    with _LOCK:
        _KEPT.clear()


def forget_toggl_entries() -> None:
    """Entries were just written: the next question reads Toggl again. A quota pause stays."""
    with _LOCK:
        if _KEPT:
            _KEPT["reads"] = []


def _instant(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _wall(moment: datetime) -> str:
    """The person's own clock, as the report writes its sessions.

    The report uses today's UTC offset for every day (``report_service.LOCAL_TZ``),
    also across a clock change. The two must agree, or every entry from before the
    change would look an hour off and its work as missing.
    """
    return moment.astimezone(datetime.now().astimezone().tzinfo).replace(tzinfo=None, microsecond=0).isoformat()


def _entry(raw: Dict[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    start = _instant(raw.get("start"))
    duration = raw.get("duration")
    if raw.get("server_deleted_at") or start is None:
        return None
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return None
    running = duration < 0  # Toggl's way of saying the timer is still on
    seconds = int((now - start).total_seconds()) if running else int(duration)
    if seconds <= 0:
        return None
    tags = [t for t in raw.get("tags") or [] if isinstance(t, str)]
    return {
        "start": _wall(start),
        "end": _wall(start + timedelta(seconds=seconds)),
        "seconds": seconds,
        "running": running,
        "projectId": raw.get("project_id"),
        "project": str(raw.get("project_name") or ""),
        "client": str(raw.get("client_name") or ""),
        # `gittan toggl-sync` posts a day's sum from a made-up start time; hive's button
        # (core/bridge_toggl_add.py) posts at the real one. Both stand for Gittan's own hours.
        "fromGittan": GITTAN_TAG in tags or any(t.startswith(f"{GITTAN_TAG}:") for t in tags),
    }


def _asked_days(day_from: str, day_to: str) -> Tuple[date, date]:
    """First day and day after the last to ask Toggl for.

    Toggl picks entries by the UTC day they start. Two days back covers an entry that
    runs past midnight also far east of UTC, where the local day starts the day before.
    """
    return date.fromisoformat(day_from) - timedelta(days=2), date.fromisoformat(day_to) + timedelta(days=2)


def _fetch(token: str, start: date, end: date) -> List[Dict[str, Any]]:
    url = f"{toggl.TOGGL_API_BASE}/api/v9/me/time_entries?start_date={start}&end_date={end}&meta=true"
    raw = _get(toggl.urlopen, url, {"Authorization": toggl._toggl_auth_header(token)})
    if raw is None:  # Toggl may write "no entries" as null
        raw = []
    if not isinstance(raw, list):
        raise ValueError("not a list of time entries")
    if len(raw) < MAX_ENTRIES:
        return [r for r in raw if isinstance(r, dict)]
    if (end - start).days <= 1:
        raise ValueError("more time entries in a day than Toggl returns")
    middle = start + (end - start) // 2
    # Whether end_date itself is included is undocumented, so an entry may come twice.
    both = _fetch(token, start, middle) + _fetch(token, middle, end)
    return list({r.get("id"): r for r in both}.values())


def _earliest_day(exc: HTTPError) -> Optional[date]:
    """The day Toggl names when it refuses a period for being too old."""
    try:
        named = re.search(r"earlier than (\d{4}-\d{2}-\d{2})", exc.read(2000).decode("utf-8", "replace"))
        return date.fromisoformat(named[1]) if named else None
    except (OSError, ValueError, HTTPException):
        return None


def fetch_days(token: str, day_from: str, day_to: str) -> List[Dict[str, Any]]:
    """Raw entries that can touch these days. Raises ``TooOld`` when Toggl keeps some of them back."""
    start, end = _asked_days(day_from, day_to)
    try:
        return _fetch(token, start, end)
    except HTTPError as exc:
        if exc.code != 400:
            raise
        earliest = _earliest_day(exc)
        if earliest is None:
            if (date.today() - date.fromisoformat(day_from)).days < SURELY_OLD_DAYS:
                raise
            raise TooOld(None) from exc
        # A local day can start on the UTC day before, so the earliest one may be cut short.
        first_whole = earliest + timedelta(days=1)
        if date.fromisoformat(day_from) < first_whole:
            raise TooOld(first_whole) from exc
        return _fetch(token, earliest, end)  # only the two days of margin were too old


def _read(token: str, day_from: str, day_to: str) -> List[Dict[str, Any]]:
    raw = fetch_days(token, day_from, day_to)
    now = datetime.now(timezone.utc)
    entries = [_entry(r, now) for r in raw]
    return sorted((e for e in entries if e), key=lambda e: e["start"])


def _gittan_projects(projects_config: Path) -> Dict[int, List[str]]:
    try:
        payload = load_projects_config_payload(projects_config)
    except (OSError, ValueError):
        return {}
    by_id: Dict[int, List[str]] = {}
    for name, project_id in build_project_id_map(payload.get("projects", [])).items():
        by_id.setdefault(project_id, []).append(name)
    return by_id


def _seconds_until_reset(exc: HTTPError) -> float:
    try:
        return max(1.0, float((exc.headers or {}).get("X-Toggl-Quota-Resets-In") or ""))
    except ValueError:
        return QUOTA_PAUSE_SECONDS


def _window(body: dict) -> Tuple[str, str]:
    day_from, day_to = parse_day(body.get("from"), "from"), parse_day(body.get("to"), "to")
    days = (date.fromisoformat(day_to) - date.fromisoformat(day_from)).days
    if days < 0:
        raise BadRequest("from must be on or before to")
    if days >= MAX_DAYS:
        raise BadRequest(f"at most {MAX_DAYS} days at a time")
    try:
        _asked_days(day_from, day_to)
    except OverflowError:
        raise BadRequest("day out of range") from None
    return day_from, day_to


def _fail(code: str, **more: Any) -> Dict[str, Any]:
    return {"ok": False, "data": {"code": code, **more}}


def toggl_entries(body: dict, projects_config: Path) -> Dict[str, Any]:
    """``{"from", "to", "refresh"?}`` -> the person's Toggl entries touching those days."""
    day_from, day_to = _window(body)
    token = toggl.resolve_toggl_api_token(SimpleNamespace())
    if not token:
        return _fail("missing_credentials")
    with _LOCK:
        if _KEPT.get("token") != token:
            _KEPT.clear()
            _KEPT.update(token=token, reads=[], paused_until=0.0, first_day=None)
        now = monotonic()
        keep = REFRESH_SECONDS if body.get("refresh") is True else KEEP_SECONDS
        # Kept entries are written on the clock of their reading: a clock change or a trip ends them.
        offset = datetime.now().astimezone().utcoffset()
        reads = [r for r in _KEPT["reads"] if now - r["at"] < KEEP_SECONDS and r["offset"] == offset]
        hit = next((r for r in reversed(reads) if r["from"] <= day_from and r["to"] >= day_to and now - r["at"] < keep), None)
        if hit is None:
            first_day = _KEPT["first_day"]
            if first_day and date.fromisoformat(day_from) < first_day:
                return TooOld(first_day).answer()  # it only moves forward, so asking again is a wasted request
            if now < _KEPT["paused_until"]:
                return _fail("quota", retryAfterSeconds=int(_KEPT["paused_until"] - now) + 1)
            try:
                entries = _read(token, day_from, day_to)
            except TooOld as exc:
                _KEPT["first_day"] = exc.first
                return exc.answer()
            except HTTPError as exc:
                if exc.code in (402, 429):
                    pause = _seconds_until_reset(exc)
                    _KEPT["paused_until"] = monotonic() + pause
                    return _fail("quota", retryAfterSeconds=int(pause), httpStatus=exc.code)
                return _fail("rejected" if exc.code in (401, 403) else "unreachable", httpStatus=exc.code)
            except (RuntimeError, OSError, ValueError, HTTPException):  # HTTPException: cut off midway
                return _fail("unreachable")
            hit = {"from": day_from, "to": day_to, "at": now, "offset": offset, "entries": entries}
            reads.append(hit)
        _KEPT["reads"] = reads
    names = _gittan_projects(projects_config)
    return {
        "ok": True,
        "data": {
            "code": "ok",
            "from": day_from,
            "to": day_to,
            "entries": [
                {**{k: v for k, v in e.items() if k != "projectId"}, "gittanProjects": names.get(e["projectId"], [])}
                for e in hit["entries"]
                if e["start"][:10] <= day_to and e["end"][:10] >= day_from
            ],
        },
    }
