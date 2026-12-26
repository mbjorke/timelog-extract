"""Bridge operation for `/__gittan/intent` (unattributed chat sessions).

The web view's answer to ``gittan intent``: list the sessions in a window that
carry hours but no project, and bind one to a project. Bindings go to the same
append-only ``intent-capture.jsonl`` the CLI writes, so a session bound in the
browser and one bound in the terminal are the same kind of record (only ``via``
differs). Nothing here edits ``timelog_projects.json``: a binding is one
decision about one conversation, not a rule that spills onto future events.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.bridge_reported import BadRequest, parse_day, parse_text

MAX_BINDINGS = 50
INTENT_FILE = "intent-capture.jsonl"

# (profiles, dt_from, dt_to) -> events. Swappable so tests need no local logs.
Collector = Callable[[Sequence[Dict[str, Any]], datetime, datetime], List[Dict[str, Any]]]


def _intent_file(data_dir: Optional[Path]) -> Optional[Path]:
    return data_dir / INTENT_FILE if data_dir is not None else None


def _load_profiles(projects_config: Path) -> List[Dict[str, Any]]:
    from core.config import load_profiles

    try:
        profiles, _cfg, _ws = load_profiles(
            str(projects_config), SimpleNamespace(project="", keywords="", email="")
        )
    except ValueError:
        return []
    return list(profiles)


def known_projects(projects_config: Path) -> List[str]:
    return [str(p.get("name")) for p in _load_profiles(projects_config) if p.get("name")]


def default_collector(profiles, dt_from, dt_to) -> List[Dict[str, Any]]:
    from collectors.cloud_agents import stored_cloud_agent_events
    from collectors.grok_bot import grok_bot_events
    from collectors.lovable_account import stored_lovable_events
    from core.runtime_collectors import NotedEvents
    from core.session_capture import collect_device_events, device_name

    events = collect_device_events(profiles, dt_from, dt_to, home=Path.home(), device=device_name(None))
    events += stored_lovable_events(profiles, dt_from, dt_to)
    bot_events, note = grok_bot_events(profiles, dt_from, dt_to)
    return NotedEvents(events + bot_events + stored_cloud_agent_events(profiles, dt_from, dt_to), note)


def _with_own_commits(projects_config: Path) -> Collector:
    """The usual sources, plus the person's own commits when those count as work."""
    from collectors.local_commits import collect_local_commits, local_commits_enabled

    if not local_commits_enabled(projects_config):
        return default_collector

    def collect(profiles, dt_from, dt_to) -> List[Dict[str, Any]]:
        from core.report_service import LOCAL_TZ, _classify_project, _make_event

        commits = collect_local_commits(
            profiles, dt_from, dt_to, Path.home(), LOCAL_TZ, _classify_project, _make_event
        )
        return default_collector(profiles, dt_from, dt_to) + commits

    return collect


def _window(body: dict) -> Tuple[datetime, datetime]:
    from core.analytics import get_date_range

    start = parse_day(body["from"], "from") if body.get("from") is not None else None
    end = parse_day(body["to"], "to") if body.get("to") is not None else None
    local_tz = datetime.now().astimezone().tzinfo or timezone.utc
    # No start: the 7 days ending at `to` (or today), the span the week view opens on.
    if start is None:
        anchor = date.fromisoformat(end) if end else datetime.now(local_tz).date()
        start = (anchor - timedelta(days=6)).isoformat()
    if end and start > end:
        raise BadRequest("from must not be after to")
    return get_date_range(start, end, local_tz)


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        stamp = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return stamp.isoformat()
    return str(value) if value is not None else None


def _row(row: Dict[str, Any]) -> Dict[str, Any]:
    first, last = row.get("first_seen"), row.get("last_seen")
    minutes = 0
    if isinstance(first, datetime) and isinstance(last, datetime):
        minutes = max(0, round((last - first).total_seconds() / 60))
    return {
        "session": row["session"],
        "source": str(row.get("source") or ""),
        "label": str(row.get("label") or ""),
        "repo": str(row.get("repo") or ""),
        "dir": str(row.get("dir") or ""),
        "firstPrompt": str(row.get("first_detail") or ""),
        "events": int(row.get("events") or 0),
        "firstSeen": _iso(first),
        "lastSeen": _iso(last),
        "spanMinutes": minutes,
    }


def intent_show(
    body: dict,
    projects_config: Path,
    data_dir: Optional[Path] = None,
    collector: Collector = default_collector,
) -> Dict[str, Any]:
    from core.intent_store import unbound_sessions

    dt_from, dt_to = _window(body)
    profiles = _load_profiles(projects_config)
    if collector is default_collector:
        collector = _with_own_commits(projects_config)
    events = collector(profiles, dt_from, dt_to)
    rows = unbound_sessions(events, path=_intent_file(data_dir))
    return {
        "ok": True,
        "data": {
            "from": dt_from.date().isoformat(),
            "to": dt_to.date().isoformat(),
            "projects": [str(p.get("name")) for p in profiles if p.get("name")],
            "sessions": [_row(r) for r in rows],
            # Why sessions can be missing, when a source could not be read or saved.
            **({"note": note} if (note := getattr(events, "note", "")) else {}),
        },
        "output": "",
    }


def parse_bindings(value: object) -> List[Tuple[str, str]]:
    if not isinstance(value, list) or not value or len(value) > MAX_BINDINGS:
        raise BadRequest(f"bindings must be a list of 1-{MAX_BINDINGS} items")
    out: List[Tuple[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise BadRequest("each binding must be an object with session and project")
        out.append((parse_text(item.get("session"), "session"), parse_text(item.get("project"), "project")))
    return out


def intent_set(body: dict, projects_config: Path, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Validate every binding before writing any (same rule as `gittan intent --set`)."""
    from core.intent_store import record_intent

    bindings = parse_bindings(body.get("bindings"))
    known = known_projects(projects_config)
    if not known:
        raise BadRequest("no configured projects to bind to; nothing was recorded")
    unknown = sorted({project for _s, project in bindings if project not in known})
    if unknown:
        raise BadRequest(f"not a configured project: {', '.join(unknown)}; nothing was recorded")
    target = _intent_file(data_dir)
    written = [
        record_intent(session, project, via="hive", path=target)
        for session, project in bindings
    ]
    return {
        "ok": True,
        "data": {"bound": [{"session": r["key"], "project": r["project"]} for r in written]},
        "output": "",
    }
