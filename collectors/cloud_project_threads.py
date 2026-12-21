"""Writer side for Claude *project* threads and the project chat.

A claude.ai project runs its chat and each of its threads as a cloud session,
but those sessions are hidden from the session list the phone/web sync reads,
and they never write a transcript to ``~/.claude/projects``. What a project
session *can* read is its own project: the chat and every thread, one message
at a time, with the server's ``created_at`` and who wrote it.

The scheduled sync saves each chat or thread page it reads and hands it to
:func:`turns_from_project_text`, which keeps one turn per message a person
wrote and drops everything else. Message text never leaves this function; a
turn carries only::

    {"at": "2026-12-21T16:19:55Z", "session": "<thread or chat id>",
     "platform": "", "project": "Gittan Masterplan",
     "title": "Log project thread sessions in Gittan",
     "message": "cmsg_…", "repo": "mbjorke/timelog-extract"}

``platform`` is the device the message was typed on. The chat UI does not
show it, but the project session behind a thread (or the chat) does: each wake
it receives lists the operator's messages by id with a note such as
``Sent from: iOS app``. :func:`platforms_from_events_text` reads that from a
saved ``list_events`` page into ``{message id: platform}``, and the script
applies it to the turns; a message with no such note keeps ``platform: ""``.

``at`` is the server's timestamp, never the clock of the container that runs
the sync. ``repo`` is the one the caller names, else the repository the thread's
own pull-request and issue links point at most often (a hint, not a rule: a
thread that names no repository gets none and classifies by the project name).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from collectors.cloud_sessions import events_page_from_text

_REPO_LINK = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull|issues)/\d+")
_SENT_FROM = re.compile(r"Sent from:\s*([^\n.]+)", re.IGNORECASE)


def platform_from_note(note: str) -> str:
    """``Sent from: iOS app`` -> ``ios``; the same words the report maps."""
    match = _SENT_FROM.search(str(note or ""))
    if not match:
        return ""
    words = match.group(1).strip().lower()
    if "ios" in words or "iphone" in words or "ipad" in words:
        return "ios"
    if "android" in words:
        return "android"
    if "desktop" in words or "mac" in words or "windows" in words:
        return "desktop_app"
    if "web" in words or "browser" in words:
        return "web"
    return words.replace(" app", "").strip()


def platforms_from_events_text(text: str) -> Dict[str, Any]:
    """``{message id: platform}`` from one saved ``list_events`` page.

    Reads only the wakes a person caused (``inbound_origin: hearth_human``):
    each lists its messages by id and says in a note which client sent them.
    Returns ``{"platforms": {...}, "has_more": bool, "first_id": str | None}``.
    """
    page = events_page_from_text(text)
    if page is None:
        return {"platforms": {}, "has_more": False, "first_id": None}
    platforms: Dict[str, str] = {}
    for event in page.get("data") or []:
        if not isinstance(event, dict):
            continue
        user = event.get("user") if isinstance(event.get("user"), dict) else {}
        inner = user.get("internal_anthropic_catchall")
        if not isinstance(inner, dict) or inner.get("inbound_origin") != "hearth_human":
            continue
        envelope = inner.get("wake_envelope")
        if not isinstance(envelope, dict):
            continue
        platform = ""
        for note in envelope.get("notes") or []:
            platform = platform_from_note(note)
            if platform:
                break
        if not platform:
            continue
        for message in envelope.get("messages") or []:
            if isinstance(message, dict) and message.get("from") == "human" and message.get("id"):
                platforms[str(message["id"])] = platform
    return {
        "platforms": platforms,
        "has_more": bool(page.get("has_more")),
        "first_id": page.get("first_id"),
    }


def _page_from_text(text: str) -> Optional[Dict[str, Any]]:
    """The read_thread / read_project_chat JSON inside a saved tool result."""
    body = text
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, list):
        body = "".join(str(b.get("text", "")) for b in parsed if isinstance(b, dict))
        try:
            parsed = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            parsed = None
    if isinstance(parsed, dict):
        return parsed if isinstance(parsed.get("messages"), list) else None
    # Text around the page: try each "{" in order, whatever the first key or
    # whitespace, and keep the first object that is a page.
    decoder = json.JSONDecoder()
    start = body.find("{")
    while start >= 0:
        try:
            page, _end = decoder.raw_decode(body, start)
        except json.JSONDecodeError:
            page = None
        if isinstance(page, dict) and isinstance(page.get("messages"), list):
            return page
        start = body.find("{", start + 1)
    return None


def repo_counts(messages: List[Dict[str, Any]]) -> Counter:
    """How often the agent's own PR/issue links point at each repository."""
    counts: Counter = Counter()
    for message in messages:
        if str(message.get("author") or "") == "user":
            continue
        for match in _REPO_LINK.findall(str(message.get("body") or "")):
            counts[match.rstrip(".")] += 1
    return counts


def repo_hint(messages: List[Dict[str, Any]]) -> str:
    """The repository the agent's own PR/issue links point at most often."""
    counts = repo_counts(messages)
    if not counts:
        return ""
    return counts.most_common(1)[0][0]


def turns_from_project_text(
    text: str,
    *,
    session: str,
    project: str,
    title: str = "",
    repo: str = "",
    author_id: str = "",
) -> Dict[str, Any]:
    """Turns for the messages a person wrote on one saved chat/thread page.

    ``author_id`` narrows to one member (the operator) in a shared project.
    Returns ``{"turns": [...], "repo_hint": str, "repo_counts": {...},
    "has_more": bool, "cursor": str | None, "readable": bool}``; ``readable``
    is false when the text holds no page at all (truncated or unknown format),
    so a caller can tell that apart from a page with nothing to keep; with no ``repo`` given, turns carry no repo and the
    caller decides whether to use the hint (pages of one thread should share
    one repo, so the script aggregates hints across pages first).
    """
    empty = {"turns": [], "repo_hint": "", "repo_counts": {}, "has_more": False,
             "cursor": None, "readable": False}
    page = _page_from_text(text)
    if page is None:
        return empty
    messages = [m for m in page.get("messages") or [] if isinstance(m, dict)]
    turns: List[Dict[str, Any]] = []
    for message in messages:
        if str(message.get("author") or "") != "user":
            continue
        if author_id and str(message.get("author_id") or "") != author_id:
            continue
        at = str(message.get("created_at") or "").strip()
        if not at:
            continue
        turn = {
            "at": at,
            "session": session,
            "platform": "",
            "project": project,
            "title": title,
            "message": str(message.get("id") or ""),
            "repo": repo,
        }
        turns.append(turn)
    return {
        "turns": turns,
        "repo_hint": repo_hint(messages),
        "repo_counts": dict(repo_counts(messages)),
        "readable": True,
        "has_more": bool(page.get("has_more")),
        "cursor": page.get("cursor"),
    }
