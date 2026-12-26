"""Git repos that recent Claude Code sessions worked in.

Wherever a freelancer keeps code (~/src, ~/Sites, ~/clients/...), the AI
session logs already name the folders that matter. Onboarding and review use
this so they can offer those repos even outside the usual workspace roots.
Only the ``cwd`` field near the top of each session file is read.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

# Only AI sessions this recent point at repos worth offering.
_AI_SESSION_MAX_AGE_DAYS = 90
_AI_SESSION_MAX_FILES = 400
_LINES_TO_SCAN = 20


def _same_dir_key(path: Path) -> tuple[int, int] | Path:
    try:
        st = path.stat()
        return (st.st_dev, st.st_ino)
    except OSError:
        return path


def _git_toplevel(start: Path) -> Path | None:
    """Nearest folder at or above ``start`` that holds a ``.git``, never ~ itself."""
    home = Path.home().resolve()
    try:
        current = start.resolve()  # a symlink to ~ must not slip past the home check
    except OSError:
        return None
    for _ in range(12):
        if current == home or current.parent == current:
            return None
        try:
            if (current / ".git").exists():
                return current
        except OSError:
            return None
        current = current.parent
    return None


def ai_session_repo_dirs(home: Path | None = None) -> list[Path]:
    """Git repos that recent Claude Code sessions worked in (their ``cwd``).

    Wherever a freelancer keeps code, the AI chats already say which folders
    matter, so onboarding can offer those repos even outside the usual roots.
    Reads only the ``cwd`` field of the first lines of each session file.
    """
    projects_dir = (home or Path.home()) / ".claude" / "projects"
    if not projects_dir.is_dir():
        return []
    cutoff = time.time() - _AI_SESSION_MAX_AGE_DAYS * 86400
    dated: list[tuple[float, Path]] = []
    try:
        candidates = list(projects_dir.glob("*/*.jsonl"))
    except OSError:
        return []
    for f in candidates:
        try:
            mtime = f.stat().st_mtime
        except OSError:  # a session file can vanish while we look
            continue
        if mtime >= cutoff:
            dated.append((mtime, f))
    dated.sort(key=lambda item: item[0], reverse=True)
    files = [f for _, f in dated]
    found: list[Path] = []
    seen: set = set()
    for session in files[:_AI_SESSION_MAX_FILES]:
        cwd = None
        try:
            with session.open("r", encoding="utf-8", errors="replace") as handle:
                for _ in range(_LINES_TO_SCAN):
                    line = handle.readline()
                    if not line:
                        break
                    try:
                        value = json.loads(line).get("cwd")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(value, str) and value.strip():
                        cwd = value.strip()
                        break
        except OSError:
            continue
        if not cwd:
            continue
        top = _git_toplevel(Path(cwd).expanduser())
        if top is None:
            continue
        try:
            top = top.resolve()
        except OSError:
            continue
        key = _same_dir_key(top)
        if key in seen:
            continue
        seen.add(key)
        found.append(top)
    return found
