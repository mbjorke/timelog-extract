"""When a person wrote in Cursor chats, from the messages Cursor keeps in its database.

Transcripts from before about April 2026 have no times (see ``cursor_transcripts``).
Next to the ``composerHeaders`` table, ``cursorDiskKV`` holds each message with one:
``composerData:<chat>`` lists the messages and ``bubbleId:<chat>:<message>`` has
``createdAt``, ``type`` (1 is the person's side) and ``isSimulatedMsg`` (Cursor wrote it).

Message text is only compared, to find copies. It never leaves this module.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

#: More than this many messages in one minute were not typed then, but copied or rewritten.
_MOST_IN_A_MINUTE = 5
_QUERY = re.compile(r"<user_query>(.*?)</user_query>", re.DOTALL)


def text_key(text: str) -> str:
    """The same for a message in the database and its prompt in a transcript."""
    inner = "\n".join(_QUERY.findall(text)) or text
    return hashlib.sha256(" ".join(inner.split()).encode("utf-8", "replace")).hexdigest()


def _overlaps(composer: Dict[str, Any], from_ms: float, to_ms: float) -> bool:
    keys = ("createdAt", "lastUpdatedAt", "conversationCheckpointLastUpdatedAt")
    times = [composer[key] for key in keys if isinstance(composer.get(key), (int, float))]
    return bool(times) and min(times) <= to_ms and max(times) >= from_ms


def _json(conn: sqlite3.Connection, key: str) -> Dict[str, Any]:
    row = conn.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (key,)).fetchone()
    try:
        value = json.loads(row[0]) if row and row[0] else None
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _sent(bubble: Dict[str, Any]) -> Optional[datetime]:
    try:
        sent = datetime.fromisoformat(str(bubble.get("createdAt") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)


def _typed(conn: sqlite3.Connection, chat: str, simulated: Set[str]) -> List[Tuple[str, Optional[datetime]]]:
    """(text key, time) per message a person sent. Adds Cursor's own to ``simulated``."""
    found = []
    headers = _json(conn, f"composerData:{chat}").get("fullConversationHeadersOnly")
    for header in headers if isinstance(headers, list) else []:
        if not isinstance(header, dict) or header.get("type") != 1:
            continue
        bubble = _json(conn, f"bubbleId:{chat}:{header.get('bubbleId')}")
        text = str(bubble.get("text") or "")
        if bubble.get("isSimulatedMsg"):
            if text.strip():
                simulated.add(text_key(text))
        elif bubble:
            found.append((text_key(text), _sent(bubble)))
    return found


def _copied(keys: List[str], earlier: Iterable[List[str]]) -> int:
    """How many messages a forked chat begins with that are from the chat it came from."""
    most = max((_same_beginning(keys, other) for other in earlier), default=0)
    # One short message, such as "go on", can begin two chats.
    return most if most > 1 else 0


def _same_beginning(one: List[str], other: List[str]) -> int:
    for at, (a, b) in enumerate(zip(one, other)):
        if a != b:
            return at
    return min(len(one), len(other))


def stored_prompt_times(
    db_path: Path, composers: Iterable[Dict[str, Any]], dt_from: datetime, dt_to: datetime
) -> Tuple[Dict[str, List[datetime]], Set[str]]:
    """Chat id → when the person wrote, and the keys of messages Cursor wrote itself."""
    from_ms, to_ms = dt_from.timestamp() * 1000, dt_to.timestamp() * 1000
    chats = sorted((c for c in composers if _overlaps(c, from_ms, to_ms)), key=lambda c: c.get("createdAt") or 0)
    times: Dict[str, List[datetime]] = {}
    simulated: Set[str] = set()
    earlier: List[List[str]] = []
    if not chats:
        return times, simulated
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return times, simulated
    try:
        for composer in chats:
            chat = str(composer["composerId"])
            messages = _typed(conn, chat, simulated)
            keys = [key for key, _sent_at in messages]
            own = [sent for _key, sent in messages[_copied(keys, earlier):] if sent is not None]
            earlier.append(keys)
            per_minute = Counter(sent.replace(second=0, microsecond=0) for sent in own)
            kept = [
                sent
                for sent in own
                if dt_from <= sent <= dt_to and per_minute[sent.replace(second=0, microsecond=0)] <= _MOST_IN_A_MINUTE
            ]
            if kept:
                times[chat] = kept
    except sqlite3.Error:
        pass  # what was read so far still counts
    finally:
        conn.close()
    return times, simulated
