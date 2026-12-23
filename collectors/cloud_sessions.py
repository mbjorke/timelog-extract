"""Claude Code cloud sessions (phone, web, desktop app) from a synced turn log.

A Claude Code session started from the Claude iPhone app, claude.ai/code or the
desktop app runs in a cloud container. Nothing about it is written on this Mac,
so no local collector can see it. The only lasting record is server-side: each
session's transcript, where every message the operator typed carries its time
and the client it was typed on (``client_platform``: ``ios``, ``web``, ...).

Something with access to that record — a scheduled cloud task, see
``docs/runbooks/device-session-capture.md`` — writes one JSON line per typed
message into ``<gittan data dir>/cloud-sessions/*.jsonl`` and pushes it to the
private data repo. This collector reads those lines like any other local
source, so the turns show up in ``gittan report`` and hive without replaying the
evidence ledger.

Line shape (extra keys are ignored)::

    {"at": "2026-10-24T16:23:18Z", "session": "session_01…",
     "platform": "ios", "repo": "mbjorke/timelog-extract"}

Claude *project* threads and the project chat (claude.ai projects) add three
optional keys: ``project`` (the Claude project's name), ``title`` (the thread's
title, shown so an invoice line can say what the time was for) and ``message``
(the server's message id, which keeps a message counted once even when it shows
up both in the chat and as a thread's first message). See
``collectors/cloud_project_threads.py`` for the writer side.

Message text is never stored. A project thread's title is shown (a plain
Claude Code session's title is not), never read into identity
(GH-354's do-not-build rule): the repo, else the Claude project's name, is the
anchor that classifies the work, and every event carries its ``session`` anchor
so ``gittan intent`` can bind a session that classifies wrong.

Missing directory, unreadable files and malformed lines never raise.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

SOURCE = "Claude Code (cloud)"
DIR_NAME = "cloud-sessions"

#: ``client_platform`` values that are not a person typing: the project
#: harness stamps its own seed/wake messages with this one.
NON_HUMAN_PLATFORMS = {"claude-in-hearth"}

#: ``client_platform`` values mapped to the words a report shows.
PLATFORM_LABELS: Dict[str, str] = {
    "ios": "iPhone",
    "android": "Android",
    "web": "web",
    "desktop_app": "desktop app",
    "desktop": "desktop app",
}


def cloud_sessions_dir(data_dir: Path) -> Path:
    return Path(data_dir) / DIR_NAME


def platform_label(platform: Any) -> str:
    key = str(platform or "").strip().lower()
    return PLATFORM_LABELS.get(key, key or "cloud")


def _parse_at(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        ts = datetime.fromisoformat(text)
    except ValueError:
        return None
    # The writer emits UTC; a naive stamp is read as UTC, never as local time.
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _iter_lines(directory: Path):
    try:
        paths = sorted(directory.glob("*.jsonl"))
    except OSError:
        return
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def collect_cloud_sessions(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """One event per typed message inside ``[dt_from, dt_to]``."""
    directory = cloud_sessions_dir(data_dir)
    if not directory.is_dir():
        return []
    results: List[Dict[str, Any]] = []
    # The writer may run twice over the same window; a turn is one event. A
    # message filed from the chat first and from its thread later keeps the
    # thread's copy (it has the title and the thread's session anchor).
    chosen: Dict[Tuple[str, str], Tuple[Dict[str, Any], datetime, str]] = {}
    for row in _iter_lines(directory):
        ts = _parse_at(row.get("at"))
        if ts is None or not (dt_from <= ts <= dt_to):
            continue
        session = str(row.get("session") or "").strip()
        key = _turn_key(row, ts, session)
        if key in chosen and not (_has_title(row) and not _has_title(chosen[key][0])):
            continue
        chosen[key] = (row, ts, session)
    for row, ts, session in chosen.values():
        repo = str(row.get("repo") or "").strip()
        claude_project = str(row.get("project") or "").strip()
        # Only Claude project threads show their title (the operator chose
        # that, 2026-12-21); a plain cloud session's title stays out.
        title = str(row.get("title") or "").strip() if claude_project else ""
        label = platform_label(row.get("platform"))
        if claude_project:
            detail = "Claude project"
            if row.get("platform"):
                detail += f" from {label}"
            detail += f" · {claude_project}"
        else:
            detail = f"Claude Code session from {label}"
        if repo:
            detail += f" · {repo}"
        if title:
            detail += f" · {title}"
        anchor_text = repo or claude_project
        project = classify_project(anchor_text, profiles)
        anchors: Dict[str, str] = {}
        if repo:
            anchors["repo"] = repo
        if session:
            anchors["session"] = session
        event = make_event(SOURCE, ts, detail, project, anchors or None)
        # Device provenance drives the report's "(Mac, iPhone)" label suffix.
        event["source_provenance"] = {"device": label, "session": session}
        results.append(event)
    results.sort(key=lambda e: e["timestamp"])
    return results


def _has_title(row: Dict[str, Any]) -> bool:
    return bool(str(row.get("title") or "").strip())


class _TurnIndex:
    """What is already on file, for the writer's skip decision.

    A row with a message id is a duplicate only of the same id (two messages
    can share a second). Time + session only matches rows without an id. A
    titled (thread) copy of a message filed untitled (from the chat) is not a
    duplicate: it is appended, and the collector prefers it.
    """

    def __init__(self) -> None:
        self.ids: Dict[str, bool] = {}
        self.untagged: Set[Tuple[str, str]] = set()
        self.all_times: Set[Tuple[str, str]] = set()

    def add(self, row: Dict[str, Any], ts: datetime, session: str) -> None:
        stamp = (ts.astimezone(timezone.utc).isoformat(), session)
        self.all_times.add(stamp)
        message = str(row.get("message") or "").strip()
        if message:
            self.ids[message] = self.ids.get(message, False) or _has_title(row)
        else:
            self.untagged.add(stamp)

    def known(self, row: Dict[str, Any], ts: datetime, session: str) -> bool:
        stamp = (ts.astimezone(timezone.utc).isoformat(), session)
        message = str(row.get("message") or "").strip()
        if not message:
            return stamp in self.all_times
        if message in self.ids:
            return self.ids[message] or not _has_title(row)
        return stamp in self.untagged


def _turn_key(row: Dict[str, Any], ts: datetime, session: str) -> Tuple[str, str]:
    """A turn's identity: the server message id when known, else time + session."""
    message = str(row.get("message") or "").strip()
    if message:
        return ("message", message)
    return (ts.isoformat(), session)


def cloud_sessions_summary(data_dir: Path) -> Dict[str, Any]:
    """Doctor view: is the directory there, and how fresh is its newest turn."""
    directory = cloud_sessions_dir(data_dir)
    if not directory.is_dir():
        return {"present": False, "turns": 0, "latest": None, "path": str(directory)}
    turns = 0
    latest: Optional[datetime] = None
    for row in _iter_lines(directory):
        ts = _parse_at(row.get("at"))
        if ts is None:
            continue
        turns += 1
        if latest is None or ts > latest:
            latest = ts
    return {"present": True, "turns": turns, "latest": latest, "path": str(directory)}


def append_turns(data_dir: Path, rows: List[Dict[str, Any]]) -> Dict[str, int]:
    """Writer side: add turns to ``cloud-sessions/YYYY-MM.jsonl``, idempotently.

    Used by the scheduled cloud sync (``scripts/cloud_sessions_append.py``). A
    turn already on file (same time and session) is skipped, so re-running a
    window appends nothing. Rows without a parseable ``at`` are rejected.
    """
    directory = cloud_sessions_dir(data_dir)
    existing = _TurnIndex()
    if directory.is_dir():
        for row in _iter_lines(directory):
            ts = _parse_at(row.get("at"))
            if ts is not None:
                existing.add(row, ts, str(row.get("session") or "").strip())
    by_month: Dict[str, List[str]] = {}
    added = skipped = rejected = 0
    for row in rows:
        ts = _parse_at(row.get("at")) if isinstance(row, dict) else None
        if ts is None:
            rejected += 1
            continue
        ts = ts.astimezone(timezone.utc)
        session = str(row.get("session") or "").strip()
        if existing.known(row, ts, session):
            skipped += 1
            continue
        existing.add(row, ts, session)
        clean = {
            "at": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "session": session,
            "platform": str(row.get("platform") or "").strip().lower(),
            "repo": str(row.get("repo") or "").strip(),
        }
        # Claude project turns: the project's name, the thread title and the
        # message id. Never message text.
        for optional in ("project", "title", "message"):
            value = str(row.get(optional) or "").strip()
            if value:
                clean[optional] = value
        by_month.setdefault(ts.strftime("%Y-%m"), []).append(
            json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
        )
        added += 1
    if by_month:
        directory.mkdir(parents=True, exist_ok=True)
        for month, lines in sorted(by_month.items()):
            with (directory / f"{month}.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
    return {"added": added, "skipped": skipped, "rejected": rejected}


def events_page_from_text(text: str) -> Optional[Dict[str, Any]]:
    """The ``list_events`` page inside a saved tool result (or ``None``).

    Accepts the raw page JSON, or a tool result that wraps it (a list of
    ``{"type": "text", "text": ...}`` blocks, or text around the JSON).
    """
    body = text
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, list):
        body = "".join(str(b.get("text", "")) for b in parsed if isinstance(b, dict))
    elif isinstance(parsed, dict):
        body = json.dumps(parsed)
    start = body.find('{"ccr"')
    if start < 0:
        start = body.find('{"data"')
    if start < 0:
        return None
    try:
        page, _end = json.JSONDecoder().raw_decode(body[start:])
    except json.JSONDecodeError:
        return None
    page = page.get("ccr", page) if isinstance(page, dict) else None
    return page if isinstance(page, dict) else None


def turns_from_events_text(text: str, *, session: str, repo: str = "") -> Dict[str, Any]:
    """Pull typed-message turns out of one saved ``list_events`` page.

    The scheduled sync saves each transcript page it reads; this keeps the
    message text out of the sync's own context. Accepts the raw page JSON, or a
    tool result that wraps it (a list of ``{"type": "text", "text": ...}``
    blocks, or text around the JSON). Only events that carry a
    ``client_platform`` count: those are messages a person typed. Tool results,
    hooks and wakes carry none.

    Returns ``{"turns": [...], "has_more": bool, "first_id": str | None}``.
    """
    page = events_page_from_text(text)
    if page is None:
        return {"turns": [], "has_more": False, "first_id": None}
    turns: List[Dict[str, Any]] = []
    for event in page.get("data") or []:
        if not isinstance(event, dict):
            continue
        user = event.get("user") if isinstance(event.get("user"), dict) else {}
        inner = user.get("internal_anthropic_catchall")
        platform = inner.get("client_platform") if isinstance(inner, dict) else None
        if not platform or str(platform).strip().lower() in NON_HUMAN_PLATFORMS:
            continue
        if inner.get("isVisibleInTranscriptOnly"):
            continue
        turns.append(
            {"at": event.get("created_at"), "session": session, "platform": platform, "repo": repo}
        )
    return {
        "turns": turns,
        "has_more": bool(page.get("has_more")),
        "first_id": page.get("first_id"),
    }
