"""Work in the person's Lovable projects, read from their own Lovable account.

One event per prompt the person sent, named after the project and what Lovable
changed because of it ("Customer portal · Added booking form"). It also covers
work done in another browser, on another computer or on the phone, which the
local ``Lovable (web)`` and ``Lovable (desktop)`` traces cannot see.

Only the moments a prompt was sent count, merged into sessions by the usual gap
rule: the time Lovable built on its own is not the person's to bill.

The sign-in is core/lovable_account.py and the stored history
core/lovable_history.py. Prompt text is never stored or shown.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.lovable_account import LovableAuthError, is_connected, load_account
from core.lovable_history import (
    REPORT_BUDGET_SECONDS,
    history_path,
    load_history,
    parse_time,
    project_counts,
    sync_history,
)
from core.mcp_http_client import McpError
from core.sources import LOVABLE_ACCOUNT_SOURCE

MAX_TITLES = 3


def lovable_account_enabled(home: Optional[Path] = None) -> Tuple[bool, Optional[str]]:
    from core.config import GittanHomeError, gittan_data_dir

    try:
        data_dir = gittan_data_dir(home)
    except GittanHomeError as exc:
        return False, str(exc)
    # Without a sign-in the hours already read still count.
    if is_connected(data_dir) or history_path(data_dir).is_file():
        return True, None
    return False, "Lovable is not connected (gittan lovable connect)"


def session_key(project_id: str) -> str:
    """The ``session`` anchor: binding it with ``gittan intent`` binds the whole project."""
    return f"lovable:{project_id}"


def _titles_per_prompt(project: Dict[str, Any]) -> List[Tuple[datetime, List[str]]]:
    """Every prompt, oldest first, with the titles of the changes made before the next one."""
    times = sorted(ts for ts in map(parse_time, (project.get("prompts") or {}).values()) if ts is not None)
    turns: List[Tuple[datetime, List[str]]] = [(ts, []) for ts in times]
    changes = [
        (ts, str(change.get("title") or ""))
        for change in (project.get("changes") or {}).values()
        if isinstance(change, dict) and (ts := parse_time(change.get("at"))) is not None
    ]
    position = -1
    for ts, title in sorted(changes):
        while position + 1 < len(turns) and turns[position + 1][0] <= ts:
            position += 1
        if position >= 0 and title and title not in turns[position][1]:
            turns[position][1].append(title)
    return turns


def events_from_history(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    account = load_account(data_dir)
    results: List[Dict[str, Any]] = []
    for project_id, project in load_history(data_dir)["projects"].items():
        if not project_counts(project_id, project, account):
            continue
        name = str(project.get("name") or "").strip() or f"Lovable project {project_id[:8]}"
        # The addresses let an existing rule for this Lovable project match. Titles
        # stay out: a word in one could move the hour to another customer.
        where = f"https://{project_id}.lovableproject.com/ https://lovable.dev/projects/{project_id} {name}"
        bucket = classify_project(where, profiles)
        for ts, titles in _titles_per_prompt(project):
            if not dt_from <= ts <= dt_to:
                continue
            shown = "; ".join(titles[:MAX_TITLES]) or "prompt"
            anchors = {"session": session_key(project_id), "label": name}
            results.append(make_event(LOVABLE_ACCOUNT_SOURCE, ts, f"{name} · {shown}", bucket, anchors))
    results.sort(key=lambda event: event["timestamp"])
    return results


def collect_lovable_account(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str]:
    """(events, note). Without contact the hours already read still count, and the note says so."""
    note = ""
    try:
        account = load_account(data_dir)
        waiting = account.get("access_token") or account.get("expired")  # expired: say so, do not go quiet
        if waiting and not sync_history(data_dir, dt_from, budget=REPORT_BUDGET_SECONDS):
            note = "Lovable: older history is still being read; the next report has more"
    except LovableAuthError as exc:
        note = f"Lovable: {exc} Showing what was read before."
    except (McpError, OSError, ValueError) as exc:
        note = f"Lovable did not answer ({exc}). Showing what was read before."
    return events_from_history(profiles, dt_from, dt_to, data_dir, classify_project, make_event), note


def stored_lovable_events(
    profiles: List[Dict[str, Any]], dt_from: datetime, dt_to: datetime, *, home: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """Events from the stored history only, for the list of sessions without a project."""
    from core.config import gittan_data_dir
    from core.session_capture import _classify, _make_event

    data_dir = gittan_data_dir(None if home is None or Path(home) == Path.home() else home)
    return events_from_history(list(profiles), dt_from, dt_to, data_dir, _classify, _make_event)
