"""Figma design-file activity from local Desktop settings and optional REST API.

Local-first: read ``settings.json`` from the Figma Desktop app (macOS / Linux /
Windows). Optional ``FIGMA_TOKEN`` adds read-only version history.

Privacy: file titles, file keys, and timestamps only. Cookies, login tokens,
document trees, comments, and ``settings.json`` identity fields are never read
into events. Spec: ``docs/sources/figma.md``.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from core.http_security import build_https_opener
from core.sources import FIGMA_SOURCE

FIGMA_API_BASE = "https://api.figma.com"
_FILE_KEY_RE = re.compile(
    r"(?:figma\.com/(?:file|design|proto|board)/|/file/|/design/)([A-Za-z0-9]+)",
    re.IGNORECASE,
)
_TIMESTAMP_KEYS = (
    "lastModified",
    "last_modified",
    "timestamp",
    "closedAt",
    "updatedAt",
    "lastOpened",
    "last_opened",
)
_MAX_API_FILES = 25
_MAX_VERSION_PAGES = 2

_figma_opener = None


def urlopen(req: Request, timeout: int = 20):
    global _figma_opener
    if _figma_opener is None:
        _figma_opener = build_https_opener("Figma")
    return _figma_opener.open(req, timeout=timeout)


def figma_settings_candidates(home: Path) -> List[Path]:
    """Known Figma Desktop settings.json locations for this home directory."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        windows = Path(appdata) / "Figma" / "settings.json"
    else:
        windows = home / "AppData" / "Roaming" / "Figma" / "settings.json"
    return [
        home / "Library" / "Application Support" / "Figma" / "settings.json",
        home / ".config" / "Figma" / "settings.json",
        home / ".config" / "figma-linux" / "settings.json",
        windows,
    ]


def detect_figma_settings(home: Path) -> Tuple[Optional[Path], str]:
    """Return (readable settings path, status text) for doctor / enablement."""
    found_unreadable = False
    for path in figma_settings_candidates(home):
        try:
            if not path.is_file():
                continue
        except OSError:
            found_unreadable = True
            continue
        if not os.access(path, os.R_OK):
            found_unreadable = True
            continue
        return path, "Readable"
    if found_unreadable:
        return None, "No read access"
    return None, "Not installed"


def resolve_figma_token(args: Any = None) -> str:
    explicit = getattr(args, "figma_token", None) if args is not None else None
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    return (os.environ.get("FIGMA_TOKEN") or "").strip()


def resolve_figma_file_keys(args: Any = None) -> List[str]:
    raw = ""
    if args is not None:
        raw = str(getattr(args, "figma_file_keys", None) or "")
    if not raw.strip():
        raw = os.environ.get("FIGMA_FILE_KEYS") or ""
    return [part.strip() for part in raw.split(",") if part.strip()]


def resolve_figma_team_id(args: Any = None) -> str:
    if args is not None:
        explicit = getattr(args, "figma_team_id", None)
        if explicit and str(explicit).strip():
            return str(explicit).strip()
    return (os.environ.get("FIGMA_TEAM_ID") or "").strip()


def figma_source_enabled(args: Any, *, local_ready: bool) -> Tuple[bool, Optional[str]]:
    """Return (enabled, disable_reason) for the Figma collector."""
    mode = str(getattr(args, "figma_source", "auto") or "auto").strip().lower()
    token = resolve_figma_token(args)
    ready = bool(local_ready or token)
    if mode not in ("auto", "on", "off"):
        return False, f"invalid figma_source mode '{mode}' (expected auto/on/off)"
    if mode == "off":
        return False, "Figma source disabled via --figma-source off"
    if mode == "on" and not ready:
        return False, "Figma on but Desktop settings and FIGMA_TOKEN are missing"
    if mode == "auto" and not ready:
        return False, "no Figma Desktop settings and no FIGMA_TOKEN (set FIGMA_TOKEN for this source)"
    return True, None


def parse_figma_timestamp(raw: Any) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        if value > 1e12:
            value = value / 1000.0
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _aware_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _in_window(ts: datetime, dt_from: datetime, dt_to: datetime) -> bool:
    stamp = _aware_utc(ts)
    return _aware_utc(dt_from) <= stamp <= _aware_utc(dt_to)


def file_key_from_path(path: str) -> str:
    match = _FILE_KEY_RE.search(path or "")
    return match.group(1) if match else ""


def _entry_title(entry: Dict[str, Any]) -> str:
    for key in ("title", "name", "fileName", "file_name"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value[:120]
    return ""


def _entry_timestamp(entry: Dict[str, Any]) -> Optional[datetime]:
    for key in _TIMESTAMP_KEYS:
        parsed = parse_figma_timestamp(entry.get(key))
        if parsed is not None:
            return parsed
    return None


def _iter_tabs(data: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    windows = data.get("windows")
    if not isinstance(windows, list):
        windows = data.get("windowsState")
    if not isinstance(windows, list):
        return
    for window in windows:
        if not isinstance(window, dict):
            continue
        tabs = window.get("tabs")
        if not isinstance(tabs, list):
            continue
        for tab in tabs:
            if isinstance(tab, dict):
                yield tab


def _iter_recent(data: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for key in ("sharedRecentlyClosedHistory", "recentFiles", "recentlyClosed"):
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict):
                yield row


def load_figma_settings(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except PermissionError as exc:
        raise RuntimeError("Figma settings.json is not readable") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Figma settings.json could not be read: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Figma settings.json is not a JSON object")
    return payload


def local_file_index(data: Dict[str, Any]) -> Dict[str, str]:
    """Map file key -> title from tabs and recent files. No identity fields."""
    titles: Dict[str, str] = {}
    for entry in list(_iter_tabs(data)) + list(_iter_recent(data)):
        path = str(entry.get("path") or entry.get("url") or "")
        key = file_key_from_path(path) or str(entry.get("fileKey") or entry.get("key") or "").strip()
        title = _entry_title(entry)
        if key and title and key not in titles:
            titles[key] = title
        elif key and key not in titles:
            titles[key] = ""
    return titles


def collect_local_events(
    data: Dict[str, Any],
    profiles,
    dt_from,
    dt_to,
    classify_project: Callable,
    make_event: Callable,
) -> List[dict]:
    events: List[dict] = []
    seen: set[Tuple[str, str, str]] = set()
    for entry in list(_iter_recent(data)) + list(_iter_tabs(data)):
        ts = _entry_timestamp(entry)
        if ts is None or not _in_window(ts, dt_from, dt_to):
            continue
        title = _entry_title(entry) or "Figma file"
        path = str(entry.get("path") or entry.get("url") or "")
        key = file_key_from_path(path) or str(entry.get("fileKey") or entry.get("key") or "").strip()
        detail = f"edited {title}"
        stamp = _aware_utc(ts).isoformat()
        dedupe = (key or title, stamp, detail)
        if dedupe in seen:
            continue
        seen.add(dedupe)
        project = classify_project(title, profiles)
        event = make_event(FIGMA_SOURCE, ts, detail, project)
        if key:
            event["figma_file_key"] = key
        events.append(event)
    events.sort(key=lambda item: item["timestamp"])
    return events


def _figma_request(token: str, path: str, query: Optional[Dict[str, Any]] = None) -> Any:
    url = f"{FIGMA_API_BASE}{path}"
    if query:
        url = f"{url}?{urlencode(query)}"
    if not url.lower().startswith("https://"):
        raise ValueError("Figma API base URL must use HTTPS to prevent token leakage over unencrypted HTTP")
    req = Request(url, method="GET")
    req.add_header("X-Figma-Token", token)
    req.add_header("Accept", "application/json")
    try:
        with urlopen(req, timeout=20) as response:
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise RuntimeError(f"Figma HTTP {exc.code}: {exc.reason}") from exc
    except URLError as exc:
        raise RuntimeError(f"Figma network error: {exc.reason}") from exc
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Figma returned a non-JSON response") from exc


def _current_user_id(token: str) -> str:
    payload = _figma_request(token, "/v1/me")
    if not isinstance(payload, dict):
        raise RuntimeError("Figma /v1/me returned an unexpected response")
    return str(payload.get("id") or "").strip()


def _team_file_keys(token: str, team_id: str) -> Dict[str, str]:
    titles: Dict[str, str] = {}
    payload = _figma_request(token, f"/v1/teams/{team_id}/projects")
    projects = payload.get("projects") if isinstance(payload, dict) else None
    if not isinstance(projects, list):
        return titles
    for project in projects:
        if not isinstance(project, dict):
            continue
        project_id = str(project.get("id") or "").strip()
        if not project_id:
            continue
        files_payload = _figma_request(token, f"/v1/projects/{project_id}/files")
        files = files_payload.get("files") if isinstance(files_payload, dict) else None
        if not isinstance(files, list):
            continue
        for item in files:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            name = str(item.get("name") or "").strip()[:120]
            if key:
                titles[key] = name
            if len(titles) >= _MAX_API_FILES:
                return titles
    return titles


def _file_versions(token: str, file_key: str) -> List[Dict[str, Any]]:
    versions: List[Dict[str, Any]] = []
    before: Optional[str] = None
    for _page in range(_MAX_VERSION_PAGES):
        query: Dict[str, Any] = {"page_size": 50}
        if before:
            query["before"] = before
        payload = _figma_request(token, f"/v1/files/{file_key}/versions", query)
        rows = payload.get("versions") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            if isinstance(row, dict):
                versions.append(row)
        last_id = str(rows[-1].get("id") or "").strip() if isinstance(rows[-1], dict) else ""
        if not last_id or last_id == before:
            break
        before = last_id
        if len(rows) < 50:
            break
    return versions


def collect_api_events(
    token: str,
    file_titles: Dict[str, str],
    profiles,
    dt_from,
    dt_to,
    classify_project: Callable,
    make_event: Callable,
    *,
    team_id: str = "",
) -> List[dict]:
    titles = dict(file_titles)
    if team_id:
        for key, name in _team_file_keys(token, team_id).items():
            titles.setdefault(key, name)
    user_id = _current_user_id(token)
    events: List[dict] = []
    for file_key in list(titles)[:_MAX_API_FILES]:
        title = titles.get(file_key) or "Figma file"
        for version in _file_versions(token, file_key):
            ts = parse_figma_timestamp(version.get("created_at"))
            if ts is None or not _in_window(ts, dt_from, dt_to):
                continue
            author = version.get("user") if isinstance(version.get("user"), dict) else {}
            author_id = str(author.get("id") or "").strip()
            if user_id and author_id and author_id != user_id:
                continue
            label = str(version.get("label") or "").strip()[:80]
            detail = f"version of {title}: {label}" if label else f"version of {title}"
            project = classify_project(f"{title} {label}".strip(), profiles)
            event = make_event(FIGMA_SOURCE, ts, detail, project)
            event["figma_file_key"] = file_key
            version_id = str(version.get("id") or "").strip()
            if version_id:
                event["figma_version_id"] = version_id
            events.append(event)
    events.sort(key=lambda item: item["timestamp"])
    return events


def collect_figma(
    profiles,
    dt_from,
    dt_to,
    home: Path,
    classify_project: Callable,
    make_event: Callable,
    args: Any = None,
) -> List[dict]:
    """Collect Figma events for the requested window from local settings and optional API."""
    settings_path, status = detect_figma_settings(home)
    token = resolve_figma_token(args)
    data: Dict[str, Any] = {}
    titles: Dict[str, str] = {}
    events: List[dict] = []

    if settings_path is not None:
        data = load_figma_settings(settings_path)
        titles = local_file_index(data)
        events.extend(
            collect_local_events(data, profiles, dt_from, dt_to, classify_project, make_event)
        )
    elif status == "No read access" and not token:
        raise RuntimeError("Figma settings.json is not readable")

    if token:
        for key in resolve_figma_file_keys(args):
            titles.setdefault(key, "")
        events.extend(
            collect_api_events(
                token,
                titles,
                profiles,
                dt_from,
                dt_to,
                classify_project,
                make_event,
                team_id=resolve_figma_team_id(args),
            )
        )

    deduped: List[dict] = []
    seen: set[Tuple[str, str, str]] = set()
    for event in events:
        key = (
            str(event.get("source") or ""),
            _aware_utc(event["timestamp"]).isoformat(),
            str(event.get("detail") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(event)
    deduped.sort(key=lambda item: item["timestamp"])
    if token and not titles and not events:
        noted = _NotedEvents(deduped)
        noted.note = (
            "Figma token present but no file keys "
            "(open files in Figma Desktop or set FIGMA_FILE_KEYS / FIGMA_TEAM_ID)"
        )
        return noted
    return deduped


class _NotedEvents(list):
    """Event list plus a collector_status note (same shape as runtime NotedEvents)."""

    def __init__(self, events) -> None:
        super().__init__(events)
        self.note = ""
