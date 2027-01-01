"""Ask which project a coding chat is for while the person is still in it.

``gittan chat-start`` is run by the Claude plugin's SessionStart hook. It is the
asking half of ``docs/specs/intent-capture.md``: ``core/intent_store.py`` has kept
the answers since July, but nothing asked until the week was closed.

It says nothing when the folder, repo or branch already gives the project, when the
chat is bound or was asked about before, and in runs without a person. Otherwise it
prints one note for the assistant, which asks and saves with ``gittan_bind_session``.
It must never get in the way of a chat: every problem means silence.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set

from core.git_tool import git_command
from core.intent_store import normalize_key, resolve_intents

ASKED_FILE = "asked-chats.jsonl"
INTENT_FILE = "intent-capture.jsonl"
CONFIG_KEY = "ask_about_chats"
MAX_NAMES = 40


def asked_chats(data_dir: Path) -> Set[str]:
    """Chats the hook has asked about: never ask twice, and accept an answer for them."""
    found: Set[str] = set()
    try:
        lines = (data_dir / ASKED_FILE).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return found
    for line in lines:
        try:
            found.add(normalize_key(json.loads(line)["session"]))
        except (ValueError, KeyError, TypeError):
            continue
    return found


def _remember(data_dir: Path, session: str) -> None:
    record = {"session": session, "asked_at": datetime.now(timezone.utc).isoformat()}
    with (data_dir / ASKED_FILE).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def _has_a_person(env: Mapping[str, str]) -> bool:
    """`claude -p` and the SDK run without anyone to answer."""
    return not str(env.get("CLAUDE_CODE_ENTRYPOINT", "")).startswith("sdk")


def _turned_off(projects_config: Path) -> bool:
    payload = json.loads(projects_config.read_text(encoding="utf-8"))
    return isinstance(payload, dict) and str(payload.get(CONFIG_KEY, "on")).strip().lower() == "off"


def _branch(cwd: str) -> str:
    try:
        done = subprocess.run(
            [git_command(), "-C", cwd, "branch", "--show-current"], capture_output=True, text=True, timeout=2, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip()


def _known_project(cwd: str, profiles: List[Dict[str, Any]]) -> bool:
    """The same signals the Claude Code collector sorts a whole chat by, minus the messages."""
    from collectors.ai_logs import _branch_leaf
    from core.domain import classify_project
    from core.repo_slug import resolve_path_repo_slug

    folder = re.sub(r"[^A-Za-z0-9]", "-", cwd).lower()
    branch = _branch_leaf({"gitBranch": _branch(cwd)}) or ""
    return bool(classify_project(f"{resolve_path_repo_slug(cwd)} {folder} {branch}", profiles, ""))


def _note(session: str, names: List[str]) -> str:
    listed = "; ".join(names[:MAX_NAMES])
    return (
        "Gittan, the person's time tracker, cannot tell which project this chat is for. "
        "Do what the person asks first. Then, at the end of your first reply, ask in one short line, in their language, "
        "which project or customer it is for, or if it is private. If their request makes one project likely, ask about that one. "
        f"Their projects: {listed}. "
        f'When they answer, save it with the tool gittan_bind_session, sessions ["{session}"], and their answer word for word. '
        "Never save a guess. If it is private, or they do not answer, save nothing and do not ask again. "
        "If you do not have that tool, do not ask."
    )


def chat_start_note(
    event: Mapping[str, Any], *, projects_config: Path, data_dir: Path, env: Mapping[str, str]
) -> Optional[str]:
    """The note for the assistant, or None when there is nothing to ask."""
    session, cwd = normalize_key(event.get("session_id")), str(event.get("cwd") or "")
    if not session or not cwd or not _has_a_person(env) or not projects_config.is_file() or _turned_off(projects_config):
        return None
    if session in asked_chats(data_dir) or ("session", session) in resolve_intents(path=data_dir / INTENT_FILE):
        return None
    from core.bridge_intent import _load_profiles

    profiles = _load_profiles(projects_config)
    names = [str(p["name"]) for p in profiles if p.get("name")]
    if not names or _known_project(cwd, profiles):
        return None
    _remember(data_dir, session)
    return _note(session, names)


def hook_output(note: str) -> str:
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}}, ensure_ascii=False
    )
