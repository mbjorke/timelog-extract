"""The first sentences of a comment in an AI coding chat, for describing the work.

An event's ``detail`` holds 70 characters and often stops in the middle of what was
built. The longer excerpt goes in the event's own ``excerpt`` field, for the same
reasons as GitHub text goes in ``text`` (``collectors/github_text.py``): ``detail``
identifies the event, decides its project and is kept in the evidence store, which
can be synced to a git repository. The excerpt is in the report only.
"""

from __future__ import annotations

import re
from typing import Any

from collectors.github_text import plain_text

MAX_EXCERPT = 300
#: Written by a program: a message envelope (`<relay from=…`), an attached file's path, a status row.
_MACHINE_RE = re.compile(r"""^(?:</?[a-z]|@?["']?[/~]|\[(?:image|request interrupted)\b)""", re.IGNORECASE)
#: "password: x", also as JSON, in bold or in code: {"password": "x"}, **password**: `x`. A quoted value goes whole.
_NAMED_SECRET_RE = re.compile(
    r"""((?:password|passwd|passphrase|pwd|secret|token|api[ _-]?key|credentials?|lösenord(?:et)?|salasana)"""
    r"""["'`*_]*\s*(?:[:=]+>?|is\b|är\b|on\b)[\s*_]*)(?![\s*_])(?:"[^"\n]*"|'[^'\n]*'|`[^`\n]*`|\S+)|(\bbearer\s+)\S+""",
    re.IGNORECASE,
)
#: A long run with both letters and digits is a key or an id, never a word.
_KEY_RE = re.compile(r"(?<![\w+/=-])(?=[\w+/=.-]*\d)(?=[\w+/=.-]*[A-Za-z])[\w+/=.-]{20,}")


def chat_excerpt(row: Any) -> str:
    """What was said in one Claude Code log row, without code, links and keys; "" when nothing was."""
    message = row.get("message") if isinstance(row, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        # Only what was said: tool calls and their results have other types.
        content = "\n".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    if not isinstance(content, str) or _MACHINE_RE.match(content.strip()):
        return ""
    # Keys go before the cut, so that half a key cannot slip through.
    text = _KEY_RE.sub("…", _NAMED_SECRET_RE.sub(lambda m: (m[1] or m[2]) + "…", content[:20_000]))
    return plain_text(text, MAX_EXCERPT)
