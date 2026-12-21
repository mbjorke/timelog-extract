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

_REPO_LINK = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull|issues)/\d+")
_PAGE_STARTS = ('{"thread_id"', '{"messages"')


def _page_from_text(text: str) -> Optional[Dict[str, Any]]:
    """The read_thread / read_project_chat JSON inside a saved tool result."""
    body = text
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict) and "messages" in parsed:
        return parsed
    if isinstance(parsed, list):
        body = "".join(str(b.get("text", "")) for b in parsed if isinstance(b, dict))
    starts = [i for i in (body.find(s) for s in _PAGE_STARTS) if i >= 0]
    if not starts:
        return None
    try:
        page, _end = json.JSONDecoder().raw_decode(body[min(starts):])
    except json.JSONDecodeError:
        return None
    return page if isinstance(page, dict) else None


def repo_hint(messages: List[Dict[str, Any]]) -> str:
    """The repository the agent's own PR/issue links point at most often."""
    counts: Counter = Counter()
    for message in messages:
        if str(message.get("author") or "") == "user":
            continue
        for match in _REPO_LINK.findall(str(message.get("body") or "")):
            counts[match.rstrip(".")] += 1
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
    Returns ``{"turns": [...], "repo_hint": str, "has_more": bool,
    "cursor": str | None}``; with no ``repo`` given, turns carry no repo and the
    caller decides whether to use the hint (pages of one thread should share
    one repo, so the script aggregates hints across pages first).
    """
    empty = {"turns": [], "repo_hint": "", "has_more": False, "cursor": None}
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
        "has_more": bool(page.get("has_more")),
        "cursor": page.get("cursor"),
    }
