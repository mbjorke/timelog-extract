"""Prompts in Cursor and Grok Build chats, from the transcripts both keep on this computer.

``~/.cursor/projects/<slug>/agent-transcripts/<id>/<id>.jsonl`` has one JSON line
per message. Since about April 2026 a prompt's text begins with the time it was
sent, to the minute: ``<timestamp>Tuesday, May 26, 2026, 7:06 PM (UTC+3)</timestamp>``.
Cursor's logs rotate within days; these files stay for months. Grok Build, which
replaced Cursor's app in November 2026, writes the same files in its own folder,
and carries older chats over with the same id.

Only the time is used. What the prompt says is never put in an event.
"""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from collectors.ai_logs import _meaningful_label
from collectors.cursor_composer import (
    MESSAGES_STORED,
    _attribution_anchors,
    _composer_created_ms,
    _composer_git_context,
    _composer_workspace_path,
    _path_dir_leaf,
    _read_composer_headers,
    classify_composer_conversation,
    cursor_state_db_path,
    is_subagent,
    load_cursor_workspaces,
)
from collectors.cursor_messages import stored_prompt_times, text_key
from core.sources import has_project

TRANSCRIPT_ROOTS = (
    Path(".cursor") / "projects",
    Path(".grok") / "agent-host-daemon" / "projects",
)
_TIMESTAMP = re.compile(
    r"<timestamp>\s*[A-Za-z]+, ([A-Z][a-z]{2})[a-z]* (\d{1,2}), (\d{4}),? (?:at )?(\d{1,2}):(\d{2})\s*([AP]M)"
    r"(?: \(UTC(?:([+-])(\d{1,2})(?::(\d{2}))?)?\))?\s*</timestamp>"
)
_MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
#: Messages the app writes as the user when a background task ends.
_NOT_TYPED = ("<task-notification", "<task_notification", "<system_notification", "<system-notification")
#: The slug of a chat that was started without a folder.
_NO_FOLDER = "empty-window"
#: A stored message closer than this to a timed prompt in the same chat is that prompt.
_SAME_PROMPT = timedelta(minutes=2)
#: A prompt closer than this to one the logs gave for the same project adds nothing.
_SAME_WORK = timedelta(minutes=5)


def parse_prompt_time(text: str, local_tz) -> Optional[datetime]:
    match = _TIMESTAMP.search(text)
    if match is None or match.group(1) not in _MONTHS:
        return None
    month, day, year, hour, minute, half, sign, off_hours, off_minutes = match.groups()
    if sign:
        offset = timedelta(hours=int(off_hours), minutes=int(off_minutes or 0))
        tz = timezone(-offset if sign == "-" else offset)
    else:
        tz = timezone.utc if "(UTC)" in match.group(0) else local_tz
    try:
        return datetime(
            int(year), _MONTHS[month], int(day), int(hour) % 12 + (12 if half == "PM" else 0), int(minute), tzinfo=tz
        )
    except ValueError:
        return None


def transcript_files(home: Path) -> Iterable[Tuple[str, Path]]:
    """``(slug, file)`` for chats a person can have typed in."""
    found = []
    for root in TRANSCRIPT_ROOTS:
        # A chat is <id>/<id>.jsonl; <id>/subagents/ holds what agents wrote to each other.
        for path in (home / root).glob("*/agent-transcripts/*/*.jsonl"):
            if path.parent.name.startswith("conductor-one-shot") or path.stem != path.parent.name:
                continue
            found.append(path)
    return [(path.parents[2].name, path) for path in sorted(found)]


def _begun(path: Path) -> float:
    """When the chat's file was made. Going on with the chat must not change the answer.

    Where the system does not tell (Linux), the time of the chat's own folder is
    used: it changes when a file is added, not when one grows.
    """
    try:
        made = getattr(path.stat(), "st_birthtime", None)
        return float(made if made is not None else path.parent.stat().st_mtime)
    except OSError:
        return float("inf")


def _prompts(path: Path) -> Iterable[str]:
    """The text of each prompt in a chat."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "<timestamp>" not in line or "user_query" not in line:
                continue  # most lines are the agent's, and long
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("role") != "user":
                continue
            message = row.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            parts = content if isinstance(content, list) else [{"text": content}]
            text = "\n".join(p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))
            if text and not any(mark in text for mark in _NOT_TYPED):
                yield text


def read_prompt_times(
    home: Path, dt_from: datetime, dt_to: datetime, local_tz, created: Optional[Dict[str, float]] = None,
    skip: Iterable[str] = (), not_typed: Iterable[str] = (),
) -> Dict[str, Tuple[str, List[datetime]]]:
    """Chat id → (folder slug, when each prompt was sent), without copies in forked chats.

    A forked chat begins with the prompts of the one it came from. They belong to the
    chat that began first: ``created`` has the times Cursor knows, by chat id. Chats
    in ``skip`` are not read: an agent wrote their prompts. ``not_typed`` has the keys
    of messages Cursor wrote itself.
    """
    files = [item for item in transcript_files(home) if item[1].stem not in skip]
    begun: Dict[str, float] = {}
    for _slug_name, path in files:
        begun[path.stem] = min(_begun(path), begun.get(path.stem, float("inf")))
    begun.update({chat: at for chat, at in (created or {}).items() if chat in begun})
    # One chat can have a file under its folder and one without: the folder tells the project.
    files.sort(key=lambda item: (begun[item[1].stem], item[1].stem, item[0] == _NO_FOLDER))
    seen: Set[str] = set()
    chats: Dict[str, Tuple[str, List[datetime]]] = {}
    for slug, path in files:
        try:
            if path.stat().st_mtime < dt_from.timestamp():
                continue
            for text in _prompts(path):
                sent = parse_prompt_time(text, local_tz)
                if sent is None or not dt_from <= sent <= dt_to or text_key(text) in not_typed:
                    continue
                key = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
                if key in seen:
                    continue
                seen.add(key)
                chats.setdefault(path.stem, (slug, []))[1].append(sent)
        except OSError:
            continue
    return chats


def _slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path).strip("-").lower()


def _folder_of(slug: str, known: Dict[str, str], home: Path) -> str:
    """The chat's folder. An unknown one is given by its slug, without the way to the home folder."""
    if folder := known.get(slug.strip("-").lower()):
        return folder
    prefix = _slug(str(home)) + "-"
    text = slug.strip("-")
    return text[len(prefix):] if text.lower().startswith(prefix) else text


def collect_cursor_transcripts(
    profiles,
    dt_from: datetime,
    dt_to: datetime,
    home: Path,
    local_tz,
    classify_project: Callable,
    make_event: Callable,
    source: str,
    logged_events: Iterable[dict] = (),
) -> Tuple[List[dict], Set[str]]:
    """One event per prompt that the logs did not give, and the ids of the chats they are from."""
    composers = {
        str(c.get("composerId") or ""): c for c in _read_composer_headers(cursor_state_db_path(home)) if isinstance(c, dict)
    }
    created = {chat: ms / 1000 for chat, c in composers.items() if (ms := _composer_created_ms(c))}
    by_agents = {chat for chat, c in composers.items() if is_subagent(c)}
    in_table = [c for chat, c in composers.items() if c.get(MESSAGES_STORED) and chat not in by_agents]
    stored, not_typed = stored_prompt_times(cursor_state_db_path(home), in_table, dt_from, dt_to)
    chats = read_prompt_times(home, dt_from, dt_to, local_tz, created, by_agents, not_typed)
    if stored:
        # Older prompts have no time in the transcript, also in chats that went on later.
        slugs = {path.stem: slug for slug, path in transcript_files(home) if slug != _NO_FOLDER}
        for chat_id, sent_at in stored.items():
            slug, timed = chats.get(chat_id, (slugs.get(chat_id, _NO_FOLDER), []))
            timed = sorted(timed)
            chats[chat_id] = (slug, timed + [sent for sent in sent_at if not _near(sent, timed, _SAME_PROMPT)])
    if not chats:
        return [], set()
    folders = [*load_cursor_workspaces(home).values(), *map(_composer_workspace_path, composers.values())]
    known = {_slug(folder): folder for folder in folders if folder}
    logged: Dict[str, List[datetime]] = {}
    for event in logged_events:
        # Without a project the chat is kept: only its own events can be sorted by hand.
        if has_project(event):
            logged.setdefault(event["project"], []).append(event["timestamp"])
    for stamps in logged.values():
        stamps.sort()
    results: List[dict] = []
    given: Set[str] = set()
    for chat_id, (slug, times) in chats.items():
        composer = composers.get(chat_id, {})
        folder = _composer_workspace_path(composer) or ("" if slug == _NO_FOLDER else _folder_of(slug, known, home))
        name = _meaningful_label(composer.get("name"))
        leaf = _path_dir_leaf(folder)
        label = name or leaf or ("Chat without a folder" if slug == _NO_FOLDER else "")
        if not label:
            continue
        attribution = classify_composer_conversation(
            composer, title=label, profiles=profiles, classify_project=classify_project, workspace_path=folder
        )
        _git_text, branch = _composer_git_context(composer)
        anchors = _attribution_anchors(label=label, dir_leaf=leaf, branch=branch, attribution=attribution)
        # So that a chat without a project can be sorted by hand, all of it at once.
        anchors["session"] = f"cursor-chat:{chat_id}"
        for sent in sorted(set(times)):
            if not _near(sent, logged.get(attribution.project, [])):
                results.append(make_event(source, sent, label, attribution.project, anchors=dict(anchors)))
                given.add(chat_id)
    # A chat that gave nothing is not replaced: what else is known about it still counts.
    return results, given


def _near(sent: datetime, others: List[datetime], within: timedelta = _SAME_WORK) -> bool:
    at = bisect_left(others, sent - within)
    return at < len(others) and others[at] <= sent + within
