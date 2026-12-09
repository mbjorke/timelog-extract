"""Total hours per project so far: confirmed (reported store) and detected (observed cache).

Used by ``gittan project-totals --json`` and ``/__gittan/project-totals`` so the
web view can answer "how much time has this project taken?" without running a
report. Both figures are sums over files already on disk; no collector runs.

The two numbers are deliberately kept apart, never added or blended:

- ``confirmedHours`` — hours the person confirmed or edited (``REPORTED_STATES``
  in ``core/reported_time.py``). This is the figure that can be called time
  worked, because a person said so.
- ``detectedMaxHours`` — the observed-cache sum behind the report's
  "Lifetime max" column. The cache is keep-max, so this is a **ceiling**, not a
  measurement (GH-543), and it only covers what survived retention (GH-537).
  It ships with the window it covers so a caller can say so.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Tuple

from core.observed_cache import observed_hours_by_project_day
from core.reported_time import reported_hours_by_project_day


def _window(days) -> Optional[Dict[str, str]]:
    days = sorted(days)
    return {"from": days[0], "to": days[-1]} if days else None


def _sum_by_project(per_day: Dict[Tuple[str, str], float]):
    hours: Dict[str, float] = {}
    days: Dict[str, set] = {}
    for (project, day), value in per_day.items():
        hours[project] = hours.get(project, 0.0) + float(value)
        days.setdefault(project, set()).add(day)
    return hours, days


def project_totals(
    home: Optional[Path] = None,
    *,
    data_dir: Optional[Path] = None,
) -> dict:
    """Per-project confirmed and detected-max hours, with the windows they cover."""
    confirmed_per_day = reported_hours_by_project_day(home, data_dir=data_dir)
    observed_per_day = observed_hours_by_project_day(home, data_dir=data_dir)
    confirmed, confirmed_days = _sum_by_project(confirmed_per_day)
    detected, _ = _sum_by_project(observed_per_day)

    rows = []
    for name in set(confirmed) | set(detected):
        own_days = confirmed_days.get(name, set())
        window = _window(own_days)
        rows.append(
            {
                "project": name,
                "confirmedHours": round(confirmed.get(name, 0.0), 2),
                "confirmedDays": len(own_days),
                "confirmedFrom": window["from"] if window else None,
                "confirmedTo": window["to"] if window else None,
                "detectedMaxHours": round(detected.get(name, 0.0), 2),
            }
        )
    rows.sort(key=lambda r: (-r["confirmedHours"], -r["detectedMaxHours"], r["project"]))
    return {
        "projects": rows,
        "confirmedWindow": _window({day for _, day in confirmed_per_day}),
        "detectedWindow": _window({day for _, day in observed_per_day}),
    }
