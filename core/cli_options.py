"""Run options dataclass and normalization (service boundary)."""

from __future__ import annotations

import argparse
import importlib.metadata
from dataclasses import dataclass
from typing import Any, List, Optional

from core.noise_profiles import DEFAULT_LOVABLE_NOISE_PROFILE, DEFAULT_NOISE_PROFILE


def package_version() -> str:
    try:
        return importlib.metadata.version("timelog-extract")
    except importlib.metadata.PackageNotFoundError:
        return "0.10.0-dev"


@dataclass
class TimelogRunOptions:
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    today: bool = False
    yesterday: bool = False
    last_3_days: bool = False
    last_week: bool = False
    last_14_days: bool = False
    last_month: bool = False
    projects_config: str = ""
    keywords: str = ""
    project: str = "default-project"
    email: str = ""
    min_session: int = 15
    min_session_passive: int = 5
    gap_minutes: int = 15
    chrome_collapse_minutes: int = 12
    chrome_raw: bool = False
    chrome_contains_url: Optional[str] = None
    exclude: str = ""
    worklog: Optional[str] = None
    worklog_format: str = "auto"
    # Optional attribution preset used to approximate "commit-first" comparisons.
    # When enabled we keep multi-project worklog behavior disabled unless explicitly requested.
    attribution_mode: Optional[str] = None
    source_strategy: str = "auto"
    screen_time: str = "auto"
    timely_memory_source: str = "off"
    activitywatch_source: str = "off"
    # GH-332 Slice 2: extend evidenced sessions into adjacent Timely Memory
    # presence (capped). Requires timely_memory_source=on. Off by default.
    presence_bracket: str = "off"
    presence_bracket_cap_minutes: int = 10
    include_uncategorized: bool = False
    only_project: Optional[str] = None
    customer: Optional[str] = None
    all_events: bool = False
    compact: bool = False
    source_summary: bool = False
    weekly: bool = False
    narrative: bool = False
    invoice_pdf: bool = False
    invoice_pdf_file: Optional[str] = None
    billable_unit: float = 0.0
    billable_round: str = "ceil"
    include_agent_billable: bool = False
    include_presence_billable: bool = False
    chrome_source: str = "on"
    safari_source: str = "auto"
    safari_history: Optional[str] = None
    mail_source: str = "auto"
    github_source: str = "auto"
    figma_source: str = "auto"
    slack_source: str = "auto"
    calendar_source: str = "off"
    teams_source: str = "auto"
    teams_access_token: Optional[str] = None
    git_source: bool = False
    calendar_names: Optional[str] = None
    github_user: Optional[str] = None
    output_format: str = "terminal"
    map_prompt: bool = True
    quiet: bool = False
    json_file: Optional[str] = None
    report_html: Optional[str] = None
    additive_summary: bool = False
    noise_profile: str = DEFAULT_NOISE_PROFILE
    lovable_noise_profile: str = DEFAULT_LOVABLE_NOISE_PROFILE
    invoice_mode: str = "baseline"
    invoice_ground_truth: Optional[str] = None
    # Durable evidence shadow log (docs/specs/local-evidence-shadow-log.md).
    # "auto" defers to the persistent "shadow_log" key in timelog_projects.json
    # (GH-274); explicit "on"/"off" from the CLI always wins. Kept unless the config says "off".
    shadow_log: str = "auto"
    # Restores stored evidence whose upstream source has rotated. "auto" does it
    # when the config keeps the log; see core/evidence_store.py::maybe_replay.
    shadow_replay: str = "auto"
    # "on" reads days that are over from Gittan's cache (core/stored_days.py); `gittan serve` uses it.
    stored_days: str = "off"
    # Spike / experiment: which attribution classifier stamps event["project"].
    # "v1" = match_terms classify_project (default). "work_unit_v2" = signals →
    # WorkUnit → customer_ref (docs/task-prompts/work-unit-v2-task.md item 1).
    attribution_classifier: str = "v1"
    # Which CLI command produced this run. Presentation (hero, empty-state
    # guidance) keys off this rather than off `all_events`: that flag is set by
    # `search`, but `report` also exposes it as a legacy alias, so inferring the
    # command from it makes `gittan report --all-events` render as Search.
    command_name: str = "report"


def split_comma_separated_list(value: Optional[str]) -> List[str]:
    """Split comma-separated user input (e.g. match terms). None or empty → []."""
    if value is None or not value.strip():
        return []
    return [t.strip() for t in value.split(",") if t.strip()]


def as_run_options(options: Any) -> TimelogRunOptions:
    allowed_fields = set(TimelogRunOptions.__dataclass_fields__.keys())
    if isinstance(options, TimelogRunOptions):
        return options
    if isinstance(options, dict):
        unknown = set(options.keys()) - allowed_fields
        if unknown:
            raise ValueError(f"Unknown run option(s): {sorted(unknown)}")
        return TimelogRunOptions(
            **{k: v for k, v in options.items() if k in allowed_fields}
        )
    if isinstance(options, argparse.Namespace):
        d = vars(options)
        unknown = set(d.keys()) - allowed_fields
        if unknown:
            raise ValueError(f"Unknown run option(s): {sorted(unknown)}")
        return TimelogRunOptions(**{k: v for k, v in d.items() if k in allowed_fields})
    raise TypeError(f"Unsupported options type: {type(options)!r}")
