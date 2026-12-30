"""Microsoft Teams collector (local History + optional Graph metadata).

Local-first: read Chromium/WebView History inside classic Teams and new Teams
v2 data roots. Optional read-only Microsoft Graph when a token is present.

Privacy: visit titles, chat topics, and meeting subjects only. IndexedDB
message stores, ``lastMessagePreview``, and message bodies are never read.

Role: passive_context (meetings carry ``teams_kind=meeting`` as scheduled
context). Spec: ``docs/task-prompts/teams-source-task.md``.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request

from collectors.chrome import chrome_time_range, chrome_ts
from core.chrome_epoch import CHROME_EPOCH_DELTA_US
from core.http_security import build_https_opener
from core.sqlite_backup import temp_sqlite_copy

TEAMS_SOURCE = "Microsoft Teams"
TEAMS_KEY = "teams"

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
_GRAPH_HOST = "graph.microsoft.com"
_MAX_GRAPH_PAGES = 10
_TEAMS_HOST_MARKERS = (
    "teams.microsoft.com",
    "teams.live.com",
    "teams.microsoft.us",
    "teams.cloud.microsoft",
)

NEW_TEAMS_NEEDS_ON = "New Teams is read only with --teams-source on; macOS then asks for access"

_teams_opener = None


def urlopen(req: Request, timeout: int = 20):
    global _teams_opener
    if _teams_opener is None:
        _teams_opener = build_https_opener("Microsoft Teams")
    return _teams_opener.open(req, timeout=timeout)


def reads_app_containers(args: Any) -> bool:
    """Whether the person asked for new Teams on macOS, with ``--teams-source on``."""
    return str(getattr(args, "teams_source", "auto") or "auto").strip().lower() == "on"


def teams_data_roots(home: Path, *, app_containers: bool = False) -> List[Path]:
    """Known Teams data roots on macOS and Linux.

    New Teams on macOS keeps its data in app containers. macOS asks before another
    app may read those, and the read waits until someone answers, which can be
    never under ``gittan serve``. So they are named only when the person asked.
    """
    roots = [
        home / "Library" / "Application Support" / "Microsoft" / "Teams",
        home / ".config" / "Microsoft" / "Microsoft Teams",
        home / ".config" / "Microsoft" / "MSTeams",
        home / ".config" / "teams-for-linux",
    ]
    if app_containers:
        roots += _app_container_roots(home)
    return roots


def _app_container_roots(home: Path) -> List[Path]:
    return [
        home
        / "Library"
        / "Containers"
        / "com.microsoft.teams2"
        / "Data"
        / "Library"
        / "Application Support"
        / "Microsoft"
        / "MSTeams",
        home / "Library" / "Group Containers" / "UBF8T346G9.com.microsoft.teams",
    ]


def new_teams_app_installed(home: Path) -> bool:
    """Whether new Teams for macOS is installed, seen without touching its data."""
    folders = [home / "Applications"]
    if home == Path.home():
        folders.append(Path("/Applications"))
    return any((folder / "Microsoft Teams.app").exists() for folder in folders)


def detect_teams_install(home: Path, *, app_containers: bool = False) -> Tuple[bool, str]:
    """Return (installed, reason). Permission errors stay visible."""
    found = False
    denied = False
    for root in teams_data_roots(home, app_containers=app_containers):
        try:
            if root.exists():
                found = True
                if not os.access(root, os.R_OK):
                    denied = True
        except PermissionError:
            denied = True
            found = True
    if denied and not teams_history_candidates(home, app_containers=app_containers):
        return True, "Full Disk Access required"
    if found:
        return True, "ok"
    if not app_containers and new_teams_app_installed(home):
        return True, NEW_TEAMS_NEEDS_ON
    return False, "Microsoft Teams not installed"


def teams_history_candidates(home: Path, *, app_containers: bool = False) -> List[Path]:
    """History DB paths under known Teams roots (classic Electron + new WebView)."""
    found: List[Path] = []
    seen: set[str] = set()
    for root in teams_data_roots(home, app_containers=app_containers):
        try:
            if not root.is_dir():
                continue
        except PermissionError:
            continue
        candidates = [root / "History"]
        webview = root / "EBWebView"
        try:
            if webview.is_dir():
                candidates.append(webview / "Default" / "History")
                candidates.extend(sorted(webview.glob("WV2Profile_*/History")))
        except PermissionError:
            continue
        try:
            for path in root.rglob("History"):
                candidates.append(path)
        except PermissionError:
            pass
        for path in candidates:
            try:
                if not path.is_file() or path.stat().st_size < 1:
                    continue
                key = str(path.resolve())
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            found.append(path)
    return found


def resolve_teams_access_token(args: Any = None) -> str:
    explicit = getattr(args, "teams_access_token", None) if args is not None else None
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    for name in ("TEAMS_ACCESS_TOKEN", "MICROSOFT_GRAPH_TOKEN"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def teams_source_enabled(args: Any, home: Optional[Path] = None) -> Tuple[bool, Optional[str]]:
    mode = str(getattr(args, "teams_source", "auto") or "auto").strip().lower()
    if mode not in ("auto", "on", "off"):
        return False, f"invalid teams_source mode '{mode}' (expected auto/on/off)"
    if mode == "off":
        return False, "Microsoft Teams source disabled via --teams-source off"
    token = resolve_teams_access_token(args)
    containers = reads_app_containers(args)
    history = teams_history_candidates(home, app_containers=containers) if home is not None else []
    installed, install_reason = (
        detect_teams_install(home, app_containers=containers) if home is not None else (False, "")
    )
    if history or token:
        return True, None
    if mode == "on":
        if installed and install_reason == "Full Disk Access required":
            return False, "Teams on but Full Disk Access required"
        return False, (
            "Teams on but no local History or Graph token "
            "(open Microsoft Teams, or set TEAMS_ACCESS_TOKEN)"
        )
    if installed and install_reason == "Full Disk Access required":
        return False, "Full Disk Access required"
    if installed and install_reason == NEW_TEAMS_NEEDS_ON:
        return False, NEW_TEAMS_NEEDS_ON
    if installed:
        return False, (
            "Teams installed; no readable History yet "
            "(open Microsoft Teams, or set TEAMS_ACCESS_TOKEN)"
        )
    return False, (
        "no Microsoft Teams History or Graph token "
        "(install Teams, or set TEAMS_ACCESS_TOKEN)"
    )


def _parse_graph_ts(raw: Any) -> Optional[datetime]:
    if isinstance(raw, dict):
        raw = raw.get("dateTime")
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, rest = text.split(".", 1)
        digits = ""
        tail = rest
        for idx, char in enumerate(rest):
            if char.isdigit():
                digits += char
            else:
                tail = rest[idx:]
                break
        else:
            tail = ""
        text = f"{head}.{digits[:6]}{tail}"
    try:
        ts = datetime.fromisoformat(text)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def _in_window(ts: datetime, dt_from: datetime, dt_to: datetime) -> bool:
    start = dt_from if dt_from.tzinfo else dt_from.replace(tzinfo=timezone.utc)
    end = dt_to if dt_to.tzinfo else dt_to.replace(tzinfo=timezone.utc)
    aware = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return start <= aware <= end


def _is_teams_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower().rstrip(".")
    return any(host == marker or host.endswith("." + marker) for marker in _TEAMS_HOST_MARKERS)


def _clean_title(title: str) -> str:
    text = (title or "").strip()
    for suffix in (" | Microsoft Teams", " - Microsoft Teams", " | Teams"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    return text[:80]


def _query_history(history_path: Path, dt_from: datetime, dt_to: datetime) -> List[Tuple[int, str, str]]:
    dt_from_cu, dt_to_cu = chrome_time_range(dt_from, dt_to, CHROME_EPOCH_DELTA_US)
    try:
        with temp_sqlite_copy(history_path) as tmp_path:
            conn = sqlite3.connect(tmp_path)
            try:
                cursor = conn.execute(
                    """
                    SELECT v.visit_time, u.url, u.title
                    FROM visits v
                    JOIN urls u ON v.url = u.id
                    WHERE v.visit_time BETWEEN ? AND ?
                    ORDER BY v.visit_time
                    """,
                    (dt_from_cu, dt_to_cu),
                )
                return [(int(row[0]), str(row[1] or ""), str(row[2] or "")) for row in cursor]
            finally:
                conn.close()
    except PermissionError as exc:
        raise RuntimeError("Full Disk Access required") from exc
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeError(f"Teams History unreadable: {exc}") from exc


def newest_visit(history_paths: Iterable[Path]) -> Optional[datetime]:
    """When Teams last wrote a visit the collector would read, or ``None``. Unreadable files are skipped."""
    newest = None
    for path in history_paths:
        try:
            visits = _query_history(
                path, datetime(2010, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)
            )
        except RuntimeError:
            continue
        times = [visit_cu for visit_cu, url, _title in visits if not url or _is_teams_url(url)]
        newest = max([newest or 0, *times]) or None
    return chrome_ts(newest, CHROME_EPOCH_DELTA_US) if newest else None


def _collect_one_history(
    history_path: Path,
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    classify_project: Callable,
    make_event: Callable,
    seen: Optional[set] = None,
) -> List[dict]:
    results: List[dict] = []
    seen_keys = seen if seen is not None else set()
    for visit_cu, url, title in _query_history(history_path, dt_from, dt_to):
        if url and not _is_teams_url(url):
            continue
        ts = chrome_ts(visit_cu, CHROME_EPOCH_DELTA_US)
        if not _in_window(ts, dt_from, dt_to):
            continue
        label = _clean_title(title) or "Teams"
        key = (ts.isoformat(), label)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        project = classify_project(f"{label} {url}", profiles)
        # Titles stay in detail for classification. Do not set anchors.label:
        # that weight is reserved for explicit operator intent.
        event = make_event(TEAMS_SOURCE, ts, label, project)
        event["_teams_event_id"] = f"history:{visit_cu}:{label}"
        event["teams_kind"] = "visit"
        results.append(event)
    return results


def _graph_get(url: str, token: str) -> Dict[str, Any]:
    parsed = urlparse(url)
    if (parsed.scheme or "").lower() != "https" or (parsed.hostname or "").lower() != _GRAPH_HOST:
        raise RuntimeError("Microsoft Graph URL must stay on https://graph.microsoft.com")
    req = Request(url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    try:
        with urlopen(req, timeout=20) as response:
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise RuntimeError(f"Microsoft Graph HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"Microsoft Graph network error: {exc.reason}") from exc
    try:
        payload = json.loads(body) if body else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError("Microsoft Graph returned a non-JSON response") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Microsoft Graph returned an unexpected response")
    return payload


def _graph_pages(
    path_or_url: str,
    token: str,
    notes: Optional[List[str]] = None,
) -> Iterable[Dict[str, Any]]:
    url = path_or_url if path_or_url.startswith("https://") else f"{GRAPH_API_BASE}{path_or_url}"
    for _ in range(_MAX_GRAPH_PAGES):
        payload = _graph_get(url, token)
        values = payload.get("value")
        if isinstance(values, list):
            for item in values:
                if isinstance(item, dict):
                    yield item
        next_link = payload.get("@odata.nextLink")
        if not next_link:
            return
        url = str(next_link)
    if notes is not None:
        notes.append(
            f"Microsoft Graph paging stopped after {_MAX_GRAPH_PAGES} pages; later items may be missing"
        )


def _is_teams_calendar_event(meeting: Dict[str, Any]) -> bool:
    """The calendar holds everything in Outlook. Keep Teams meetings the person did not decline."""
    if not meeting.get("isOnlineMeeting"):
        return False
    if str(meeting.get("onlineMeetingProvider") or "unknown").startswith("skype"):
        return False
    return str((meeting.get("responseStatus") or {}).get("response") or "").lower() != "declined"


def _collect_pages(path: str, token: str, notes: List[str], errors: List[str]) -> List[Dict[str, Any]]:
    """Read all pages; if one fails, keep the pages that were already read."""
    items: List[Dict[str, Any]] = []
    try:
        for item in _graph_pages(path, token, notes=notes):
            items.append(item)
    except RuntimeError as exc:
        errors.append(str(exc))
    return items


def collect_graph_metadata(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    token: str,
    classify_project: Callable,
    make_event: Callable,
    notes: Optional[List[str]] = None,
) -> List[dict]:
    """Chat topics and meeting subjects only — never messages or previews."""
    results: List[dict] = []
    start = dt_from.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = dt_to.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors: List[str] = []
    page_notes: List[str] = []

    # /me/chats does not support $select. Without $expand=lastMessagePreview,
    # Graph leaves message previews out of the response.
    chats = _collect_pages("/me/chats?$top=50", token, page_notes, errors)

    for chat in chats:
        ts = _parse_graph_ts(chat.get("lastUpdatedDateTime") or chat.get("createdDateTime"))
        if ts is None or not _in_window(ts, dt_from, dt_to):
            continue
        topic = str(chat.get("topic") or "").strip()
        chat_type = str(chat.get("chatType") or "chat").strip() or "chat"
        label = topic[:80] if topic else f"Teams {chat_type}"
        project = classify_project(label, profiles)
        event = make_event(TEAMS_SOURCE, ts, label, project)
        chat_id = str(chat.get("id") or "")
        if chat_id:
            event["_teams_event_id"] = f"chat:{chat_id}:{ts.isoformat()}"
        event["teams_kind"] = "chat"
        results.append(event)

    meetings = _collect_pages(
        "/me/calendar/calendarView"
        f"?startDateTime={start}&endDateTime={end}"
        "&$select=id,subject,start,end,isAllDay,isCancelled,isOnlineMeeting,onlineMeetingProvider,sensitivity,responseStatus"
        "&$top=50",
        token,
        page_notes,
        errors,
    )

    for meeting in meetings:
        if meeting.get("isAllDay") or meeting.get("isCancelled") or not _is_teams_calendar_event(meeting):
            continue
        start_info = meeting.get("start") or {}
        ts = _parse_graph_ts(start_info)
        if ts is None or not _in_window(ts, dt_from, dt_to):
            continue
        private = str(meeting.get("sensitivity") or "normal").lower() != "normal"
        subject = "" if private else str(meeting.get("subject") or "").strip()
        label = subject[:80] if subject else "Teams meeting"
        project = classify_project(label, profiles)
        event = make_event(TEAMS_SOURCE, ts, label, project)
        meeting_id = str(meeting.get("id") or "")
        if meeting_id:
            event["_teams_event_id"] = f"meeting:{meeting_id}"
        event["teams_kind"] = "meeting"
        results.append(event)
    if notes is not None:
        notes.extend(page_notes + errors)
    elif errors and not results:
        raise RuntimeError("; ".join(errors))
    return results


def collect_teams(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    home: Path,
    classify_project: Callable,
    make_event: Callable,
    *,
    token: str = "",
    app_containers: bool = False,
) -> List[dict]:
    """Collect Teams evidence in ``[dt_from, dt_to]``.

    Raises:
        RuntimeError: local History or Graph failed, so the empty result is
            diagnosable via ``collector_status``.
    """
    events: List[dict] = []
    errors: List[str] = []
    seen: set[Tuple[str, str]] = set()
    for history_path in teams_history_candidates(home, app_containers=app_containers):
        try:
            events.extend(
                _collect_one_history(
                    history_path,
                    profiles,
                    dt_from,
                    dt_to,
                    classify_project,
                    make_event,
                    seen=seen,
                )
            )
        except RuntimeError as exc:
            errors.append(str(exc))
    if token:
        notes: List[str] = []
        try:
            events.extend(
                collect_graph_metadata(
                    profiles,
                    dt_from,
                    dt_to,
                    token,
                    classify_project,
                    make_event,
                    notes=notes,
                )
            )
        except RuntimeError as exc:
            errors.append(str(exc))
        errors.extend(notes)
    hard_errors = [text for text in errors if "paging stopped" not in text]
    if hard_errors and not events:
        raise RuntimeError("; ".join(hard_errors))
    events.sort(key=lambda row: row["timestamp"])
    if errors:
        noted = NotedEvents(events)
        noted.note = "; ".join(errors)
        return noted
    return events


class NotedEvents(list):
    """Events plus a collector_status note when one Teams path failed."""

    def __init__(self, events) -> None:
        super().__init__(events)
        self.note = ""
