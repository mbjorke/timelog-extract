"""Cursor and Grok Build cloud agents, read from the person's own account.

One event per run, at the moment the person started it, named after the agent
and its repository. How long the agent then worked on its own is not the
person's time to bill. See core/cloud_agents.py for the reading.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.cloud_agents import (
    REPORT_BUDGET_SECONDS,
    CloudAgentsError,
    Run,
    api_key,
    history_path,
    load_history,
    own_runs,
    run_project,
    sync_history,
)
from core.integration_keys import StoreError
from core.sources import CLOUD_AGENTS_SOURCE


def cloud_agents_enabled(home: Optional[Path] = None) -> Tuple[bool, Optional[str]]:
    from core.config import GittanHomeError, gittan_data_dir

    try:
        data_dir = gittan_data_dir(home)
    except GittanHomeError as exc:
        return False, str(exc)
    # Without a key the hours already read still count.
    if api_key(data_dir) or history_path(data_dir).is_file():
        return True, None
    return False, "No Cursor/Grok key saved (gittan cloud-agents connect)"


def _session(agent_id: str, agent: Dict[str, Any], run: Run, placed: bool) -> str:
    """The key a person sorts by: one per agent, except for runs their own repository places.

    One agent can work for several customers, so a choice made for the runs without
    a project must not move those that a repository of their own already placed. A run
    whose own repository fits no project stays with the agent, so that a choice made
    before the run named its repository still holds.
    """
    if not placed or set(run.repos) == set(agent.get("repos") or []):
        return f"cloud-agent:{agent_id}"
    return f"cloud-agent:{agent_id}:{','.join(sorted(run.repos))}"


def events_from_history(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for agent_id, agent in load_history(data_dir)["agents"].items():
        name = str(agent.get("name") or "").strip() or "Cloud agent"
        for run in own_runs(agent):
            if not dt_from <= run.started <= dt_to:
                continue
            # Only the repository decides the project: a word in the name could move
            # the hour to another customer.
            project = run_project(run, lambda text: classify_project(text, profiles))
            placed = project != classify_project("", profiles)
            anchors = {"session": _session(agent_id, agent, run, placed), "label": name}
            detail = name
            if len(run.repos) == 1:
                anchors["repo"] = run.repos[0]
                detail = f"{name} · {run.repos[0]}"
            results.append(make_event(CLOUD_AGENTS_SOURCE, run.started, detail, project, anchors))
    results.sort(key=lambda event: event["timestamp"])
    return results


def collect_cloud_agents(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str]:
    """(events, note). Without contact the hours already read still count, and the note says so."""
    note = ""
    if api_key(data_dir):
        try:
            if not sync_history(data_dir, dt_from, budget=REPORT_BUDGET_SECONDS):
                note = "Cloud agents: older runs are still being read; the next report has more"
        except (CloudAgentsError, StoreError, OSError) as exc:
            note = f"{exc} Showing what was read before."
    return events_from_history(profiles, dt_from, dt_to, data_dir, classify_project, make_event), note


def stored_cloud_agent_events(
    profiles: List[Dict[str, Any]], dt_from: datetime, dt_to: datetime, *, home: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """Events from the stored history only, for the list of sessions without a project."""
    from core.config import gittan_data_dir
    from core.session_capture import _classify, _make_event

    data_dir = gittan_data_dir(None if home is None or Path(home) == Path.home() else home)
    return events_from_history(list(profiles), dt_from, dt_to, data_dir, _classify, _make_event)
