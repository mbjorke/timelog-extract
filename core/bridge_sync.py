"""Read-only sync source discovery and calendar-name resolution for ``gittan serve``.

Keeps ``gittan serve`` fast and honest:
- Resolves configured calendar names using the same order as ``briox-buddy/dev/export.mjs``
  (``GITTAN_CALENDAR_NAMES`` env var, ``<data_dir>/calendar-names``, or ``calendar_names``
  in ``timelog_projects.json``) so the local bridge includes calendar events when opted in.
- Discovers which local and external systems can be synced on this machine without making
  network calls or spawning subprocesses, so the web view's Sync button shows an accurate
  count of connected systems.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from core.config import load_projects_config_payload

ENV_CALENDAR_NAMES = "GITTAN_CALENDAR_NAMES"
_CONTROL_RE = re.compile(r"[\0\r\n\t]")


def _sanitize_calendar_names(raw: str) -> str:
    parts: list[str] = []
    for piece in raw.split(","):
        cleaned = " ".join(_CONTROL_RE.sub(" ", piece).split())
        if not cleaned or cleaned.startswith("-"):
            continue
        parts.append(cleaned)
    return ",".join(parts)


def _read_calendar_names_file(path: Path) -> str:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = []
    for line in raw.splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            lines.append(entry)
    return _sanitize_calendar_names(",".join(lines))


def _calendar_names_from_config(payload: dict[str, Any]) -> str:
    value = payload.get("calendar_names")
    if isinstance(value, str):
        return _sanitize_calendar_names(value)
    if isinstance(value, list):
        items = [str(v).strip() for v in value if isinstance(v, str) and v.strip()]
        return _sanitize_calendar_names(",".join(items))
    return ""


def _safe_load_config(projects_config: Path) -> dict[str, Any]:
    try:
        payload = load_projects_config_payload(projects_config)
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_calendar_names(
    projects_config: Path,
    data_dir: Optional[Path] = None,
) -> str:
    """Resolve opt-in calendar names for ``gittan serve`` reports.

    Order:
    1. ``GITTAN_CALENDAR_NAMES`` environment variable.
    2. ``<data_dir>/calendar-names`` (one entry per line, ``#`` comments ignored).
    3. ``calendar_names`` in ``timelog_projects.json``.
    """
    from_env = _sanitize_calendar_names(os.environ.get(ENV_CALENDAR_NAMES, ""))
    if from_env:
        return from_env
    if data_dir is not None:
        from_file = _read_calendar_names_file(data_dir / "calendar-names")
        if from_file:
            return from_file
    return _calendar_names_from_config(_safe_load_config(projects_config))


def _readable(path: Path) -> bool:
    try:
        return path.exists() and os.access(path, os.R_OK)
    except OSError:
        return False


def _worklog_exists(payload: dict[str, Any], projects_config: Path) -> bool:
    candidates: list[Path] = []
    top = payload.get("worklog")
    if isinstance(top, str) and top.strip():
        p = Path(top.strip()).expanduser()
        candidates.append(p if p.is_absolute() else projects_config.parent / p)
    for profile in payload.get("projects") or []:
        if not isinstance(profile, dict):
            continue
        raw = profile.get("worklog")
        if isinstance(raw, str) and raw.strip():
            p = Path(raw.strip()).expanduser()
            candidates.append(p if p.is_absolute() else projects_config.parent / p)
    return any(p.is_file() and os.access(p, os.R_OK) for p in candidates)


def _has_git_repo(payload: dict[str, Any]) -> bool:
    for profile in payload.get("projects") or []:
        if not isinstance(profile, dict):
            continue
        raw = profile.get("git_repo")
        if isinstance(raw, str) and raw.strip():
            if _readable(Path(raw.strip()).expanduser()):
                return True
    return False


def discover_sync_sources(
    projects_config: Path,
    data_dir: Optional[Path] = None,
    *,
    home: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Inspect local and external systems available to sync against.

    Strictly read-only and offline (filesystem + env checks only). Returns one
    dict per detected/configured system: ``{id, name, kind, ready, detail}``.
    Uninstalled local apps are omitted so the count reflects real systems on
    this machine.
    """
    from collectors.antigravity import antigravity_base_dir
    from collectors.calendar import detect_calendar_db, parse_calendar_roles
    from collectors.chrome import chrome_history_paths
    from collectors.conductor import _find_conductor_db
    from collectors.github import github_source_enabled
    from collectors.jira import jira_sync_enabled
    from collectors.lovable_cache import lovable_desktop_has_cache_signals
    from collectors.lovable_desktop import (
        lovable_desktop_has_storage_signals,
        lovable_desktop_history_candidates,
    )
    from collectors.mail import detect_mail_root
    from collectors.toggl import toggl_source_enabled
    from collectors.vscode import vscode_base_dirs
    from collectors.windsurf import windsurf_base_dirs
    from collectors.zed import _find_zed_db
    from core.nocfo_client import inspect_nocfo_credentials

    user_home = home if home is not None else Path.home()
    payload = _safe_load_config(projects_config)
    sources: list[dict[str, Any]] = []

    def add(source_id: str, name: str, kind: str, ready: bool, detail: str) -> None:
        sources.append(
            {
                "id": source_id,
                "name": name,
                "kind": kind,
                "ready": ready,
                "detail": detail,
            }
        )

    # 1. Calendar (local macOS Calendar DB; includes synced Google/iCloud calendars)
    cal_db, cal_status = detect_calendar_db(user_home)
    cal_names = resolve_calendar_names(projects_config, data_dir)
    cal_roles = parse_calendar_roles(cal_names)
    if cal_db is not None:
        if cal_roles:
            add("calendar", "Calendar", "calendar", True, cal_names)
        else:
            add(
                "calendar",
                "Calendar",
                "calendar",
                False,
                "Readable; configure calendar_names to include in sync",
            )
    elif cal_status == "Full Disk Access required":
        add("calendar", "Calendar", "calendar", False, cal_status)

    # 2. External API systems (credentials/configuration present; no network calls)
    gh_enabled, _ = github_source_enabled(SimpleNamespace(github_source="auto", github_user=None))
    if gh_enabled:
        add("github", "GitHub", "external", True, "Configured")

    toggl_enabled, _ = toggl_source_enabled(SimpleNamespace(toggl_source="auto"))
    if toggl_enabled:
        add("toggl", "Toggl", "external", True, "Configured")

    jira_enabled, _ = jira_sync_enabled(SimpleNamespace(jira_sync="auto"))
    if jira_enabled:
        add("jira", "Jira", "external", True, "Configured")

    if inspect_nocfo_credentials().credentials is not None:
        add("nocfo", "NoCFO", "external", True, "Credentials present")

    # 3. Local activity sources (detected & readable on this machine)
    if _readable(user_home / ".claude" / "projects"):
        add("claude-code", "Claude Code CLI", "local", True, "Readable")

    if _readable(user_home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"):
        add("claude-desktop", "Claude Desktop", "local", True, "Readable")

    if _readable(user_home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "storage.json"):
        add("cursor", "Cursor", "local", True, "Readable")

    if any(_readable(base / "logs") for base in vscode_base_dirs(user_home)):
        add("vscode", "VS Code", "local", True, "Logs readable")

    if _readable(antigravity_base_dir(user_home) / "logs"):
        add("antigravity", "Antigravity", "local", True, "Logs readable")

    if any(_readable(base / "logs") for base in windsurf_base_dirs(user_home)):
        add("devin-desktop", "Devin Desktop", "local", True, "Logs readable")

    if _readable(user_home / ".codex" / "session_index.jsonl"):
        add("codex-ide", "Codex IDE", "local", True, "Readable")

    if _readable(user_home / ".gemini" / "tmp"):
        add("gemini-cli", "Gemini CLI", "local", True, "Readable")

    zed_db = _find_zed_db(user_home)
    if zed_db is not None and _readable(zed_db):
        add("zed", "Zed", "local", True, "Readable")

    conductor_db = _find_conductor_db(user_home)
    if conductor_db is not None and _readable(conductor_db):
        add("conductor", "Conductor", "local", True, "Readable")

    if chrome_history_paths(user_home):
        add("chrome", "Chrome", "local", True, "History readable")

    if (
        lovable_desktop_history_candidates(user_home)
        or lovable_desktop_has_storage_signals(user_home)
        or lovable_desktop_has_cache_signals(user_home)
    ):
        add("lovable-desktop", "Lovable (desktop)", "local", True, "Readable")

    mail_root, _ = detect_mail_root(user_home)
    if mail_root is not None:
        add("apple-mail", "Apple Mail", "local", True, "Readable")

    if _worklog_exists(payload, projects_config):
        add("timelog", "TIMELOG.md", "local", True, "Readable")

    if _has_git_repo(payload):
        add("git", "Git commits", "local", True, "Configured repos readable")

    return sources
