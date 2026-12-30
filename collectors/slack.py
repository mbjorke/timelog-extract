"""Slack activity via the read-only Web API (optional; requires a user token).

Collects messages the authenticated user sent. Message text is discarded;
events keep timestamps plus workspace/channel labels for classification.
See docs/specs/slack-source.md.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from core.http_security import build_https_opener
from core.sources import SLACK_SOURCE

SLACK_API_BASE = "https://slack.com/api"
SEARCH_COUNT = 100
# Slack search.messages documents a maximum of 100 pages.
MAX_PAGES = 100

# A direct message is named after the other person's user id.
_USER_ID_RE = re.compile(r"[UW][A-Z0-9]{6,}")

_slack_opener = None


class SlackApiError(RuntimeError):
    """Slack answered, and refused. ``code`` is Slack's own word, never the token."""

    def __init__(self, code: str) -> None:
        super().__init__(f"Slack API error: {code}")
        self.code = code


def urlopen(req: Request, timeout: int = 20):
    global _slack_opener
    if _slack_opener is None:
        _slack_opener = build_https_opener("Slack")
    return _slack_opener.open(req, timeout=timeout)


def resolve_slack_token(args: Any = None) -> str:
    """CLI override, then SLACK_USER_TOKEN / SLACK_API_TOKEN, then hive store."""
    if args is not None:
        explicit = getattr(args, "slack_token", None) or getattr(args, "slack_api_token", None)
        if explicit and str(explicit).strip():
            return str(explicit).strip()
    for env_name in ("SLACK_USER_TOKEN", "SLACK_API_TOKEN"):
        env = (os.environ.get(env_name) or "").strip()
        if env:
            return env
    from core.integration_keys import stored_value

    return stored_value("slack", "api_token")


def slack_source_enabled(args: Any) -> tuple[bool, Optional[str]]:
    """Return (enabled, disable_reason) for auto/on/off plus token presence."""
    mode = str(getattr(args, "slack_source", "auto") or "auto").strip().lower()
    if mode not in ("auto", "on", "off"):
        return False, f"invalid slack_source mode '{mode}' (expected auto/on/off)"
    if mode == "off":
        return False, "Slack source disabled via slack_source=off"
    token = resolve_slack_token(args)
    if mode == "on" and not token:
        return False, "Slack on but no user token (set SLACK_USER_TOKEN)"
    if mode == "auto" and not token:
        return False, "no Slack user token (set SLACK_USER_TOKEN for this source)"
    if not token:
        return False, "no Slack user token"
    return True, None


def slack_desktop_candidates(home: Path) -> List[Path]:
    """Known Slack desktop data dirs. Detection only; never read as evidence."""
    return [
        home / "Library" / "Application Support" / "Slack",
        home / ".config" / "Slack",
    ]


def detect_slack_desktop(home: Path) -> Optional[Path]:
    for path in slack_desktop_candidates(home):
        if path.is_dir():
            return path
    return None


def parse_slack_ts(raw: Any) -> Optional[datetime]:
    """Slack message ts is unix seconds with a fractional suffix."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def channel_label(channel: Any) -> str:
    """Privacy-safe channel label: names for channels, generic labels for DMs."""
    if not isinstance(channel, dict):
        return "unknown channel"
    name = str(channel.get("name") or "").strip()
    # The flags can be missing, so the id and the name are checked as well.
    if channel.get("is_im") or str(channel.get("id") or "").startswith("D") or _USER_ID_RE.fullmatch(name):
        return "direct message"
    if channel.get("is_mpim") or name.startswith("mpdm-"):
        return "group message"
    if name:
        return f"#{name}" if not name.startswith("#") else name
    return "unknown channel"


def workspace_label(match: Dict[str, Any]) -> str:
    team = match.get("team")
    if isinstance(team, dict):
        name = str(team.get("name") or team.get("domain") or "").strip()
        if name:
            return name
    for key in ("team_name", "workspace"):
        name = str(match.get(key) or "").strip()
        if name:
            return name
    return ""


def event_detail(match: Dict[str, Any]) -> str:
    channel = channel_label(match.get("channel"))
    workspace = workspace_label(match)
    thread = str(match.get("thread_ts") or "").strip()
    ts = str(match.get("ts") or "").strip()
    action = "replied in a thread" if thread and thread != ts else "posted"
    if workspace:
        return f"{action} in {channel} ({workspace})"
    return f"{action} in {channel}"


def classify_text(match: Dict[str, Any]) -> str:
    parts = [workspace_label(match), channel_label(match.get("channel"))]
    return " ".join(part for part in parts if part)


def _search_window_query(dt_from: datetime, dt_to: datetime) -> str:
    """Slack after/before are exclusive dates; pad one day and filter later."""
    start = _aware(dt_from).date() - timedelta(days=1)
    end = _aware(dt_to).date() + timedelta(days=1)
    return f"from:me after:{start.isoformat()} before:{end.isoformat()}"


def _slack_get(token: str, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    url = f"{SLACK_API_BASE}/{method}?{urlencode(params)}"
    if not url.lower().startswith("https://"):
        raise ValueError("Slack API base URL must use HTTPS to prevent token leakage")
    # http.client names the whole header, token included, when it refuses a line break.
    if not re.fullmatch(r"[!-~]+", token):
        raise ValueError("Slack token contains characters that are not allowed; save it again")
    req = Request(url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    try:
        with urlopen(req, timeout=20) as response:
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise RuntimeError(f"Slack API HTTP {exc.code}: {exc.reason}") from exc
    except URLError as exc:
        raise RuntimeError(f"Slack API network error: {exc.reason}") from exc
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Slack API returned a non-JSON response") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("Slack API returned an unexpected response")
    if not parsed.get("ok"):
        raise SlackApiError(str(parsed.get("error") or "unknown_error"))
    return parsed


def verify_token(token: str) -> None:
    """Raise unless ``token`` may run the one search the collector needs."""
    _slack_get(token, "search.messages", {"query": "from:me", "count": 1})


def collect_user_messages(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    *,
    token: str,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
    notes: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Fetch the user's own messages in ``[dt_from, dt_to]`` and drop bodies."""
    if not token:
        return []

    dt_from_utc = _aware(dt_from).astimezone(timezone.utc)
    dt_to_utc = _aware(dt_to).astimezone(timezone.utc)
    query = _search_window_query(dt_from, dt_to)
    events: List[Dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    last_page = 0
    reported_pages: Optional[int] = None

    for page in range(1, MAX_PAGES + 1):
        last_page = page
        payload = _slack_get(
            token,
            "search.messages",
            {"query": query, "count": SEARCH_COUNT, "page": page, "sort": "timestamp"},
        )
        messages = payload.get("messages") if isinstance(payload.get("messages"), dict) else {}
        matches = messages.get("matches") if isinstance(messages, dict) else None
        if not isinstance(matches, list) or not matches:
            break
        for match in matches:
            if not isinstance(match, dict):
                continue
            ts = parse_slack_ts(match.get("ts"))
            if ts is None:
                continue
            if ts < dt_from_utc or ts > dt_to_utc:
                continue
            channel = match.get("channel") if isinstance(match.get("channel"), dict) else {}
            channel_id = str(channel.get("id") or "")
            dedupe_key = f"{channel_id}:{match.get('ts')}"
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            detail = event_detail(match)
            project = classify_project(classify_text(match), profiles)
            row = make_event(SLACK_SOURCE, ts, detail, project)
            provenance: Dict[str, Any] = {}
            if match.get("ts") is not None:
                provenance["slack_ts"] = str(match.get("ts"))
                row["_slack_ts"] = str(match.get("ts"))
            if channel_id:
                provenance["slack_channel_id"] = channel_id
                row["_slack_channel_id"] = channel_id
            team = match.get("team")
            team_id = ""
            if isinstance(team, dict):
                team_id = str(team.get("id") or "")
            elif team:
                team_id = str(team)
            if team_id:
                provenance["slack_team"] = team_id
                row["_slack_team"] = team_id
            if provenance:
                row["source_provenance"] = provenance
            events.append(row)
        paging = messages.get("paging") if isinstance(messages, dict) else None
        pages = paging.get("pages") if isinstance(paging, dict) else None
        if isinstance(pages, int):
            reported_pages = pages
        if not isinstance(pages, int) or page >= pages:
            break
    else:
        truncated = True

    if truncated and notes is not None:
        total = reported_pages if reported_pages is not None else "more"
        notes.append(
            f"Slack search stopped after {last_page} pages ({total} reported); later messages may be missing"
        )

    events.sort(key=lambda event: event["timestamp"])
    return events
