"""Bridge route ``cloud-automations``: cloud agents a program started, per project.

They are kept apart from the hours: nobody was there. But a customer's
automations are worth seeing, so hive lists them beside the person's own time.
Reads only what the last report stored; asks the service nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.bridge_reported import BadRequest, parse_day


def automation_rows(
    profiles: Sequence[Dict[str, Any]], dt_from: datetime, dt_to: datetime, data_dir: Path
) -> List[Dict[str, Any]]:
    from core.cloud_agents import automatic_runs, load_history
    from core.session_capture import _classify

    rows = []
    for agent in load_history(data_dir)["agents"].values():
        repos = [str(repo) for repo in agent.get("repos") or []]
        for started, seconds in automatic_runs(agent):
            if dt_from <= started <= dt_to:
                rows.append(
                    {
                        "project": _classify(" ".join(repos), list(profiles)),
                        "name": str(agent.get("name") or ""),
                        "repo": repos[0] if repos else "",
                        "start": started.astimezone().isoformat(timespec="seconds"),
                        "seconds": seconds,
                    }
                )
    return sorted(rows, key=lambda row: (datetime.fromisoformat(row["start"]), row["name"]))


def cloud_automations(body: dict, projects_config: Path, data_dir: Optional[Path]) -> Dict[str, Any]:
    from core.analytics import get_date_range
    from core.bridge_intent import _load_profiles
    from core.config import gittan_data_dir

    start, end = parse_day(body.get("from"), "from"), parse_day(body.get("to"), "to")
    if start > end:
        raise BadRequest("from must not be after to")
    local_tz = datetime.now().astimezone().tzinfo or timezone.utc
    dt_from, dt_to = get_date_range(start, end, local_tz)
    rows = automation_rows(_load_profiles(projects_config), dt_from, dt_to, data_dir or gittan_data_dir())
    return {"ok": True, "data": {"runs": rows}}
