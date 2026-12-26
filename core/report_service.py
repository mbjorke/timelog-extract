"""End-to-end report orchestration: collect, aggregate, and CLI output side effects."""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple, Union

from core import domain as core_domain
from core.analytics import (
    estimate_hours_by_day as core_estimate_hours_by_day,
    get_date_range as core_get_date_range,
    group_by_day as core_group_by_day,
)
from core.chrome_epoch import CHROME_EPOCH_DELTA_US
from core.cli import TimelogRunOptions, as_run_options
from core.config import load_profiles, resolve_worklog_path as core_resolve_worklog_path
from core.events import (
    dedupe_events as core_dedupe_events,
    event_key as core_event_key,
    filter_included_events,
    make_event as core_make_event,
)
from core.observed_cache import observed_lifetime_hours
from core.report_runtime import (
    build_run_context,
    collect_runtime_events,
)
from core.workspace_root import runtime_workspace_root
from core.work_unit_classifier import resolve_attribution_classify_fn
from core.report_aggregate import AggregationResult, aggregate_report
from core.presence_estimated import PresenceEstimatedResult, compute_presence_estimated
from core.presence_edge_gaps import EdgeGapReport, measure_session_edge_gaps
from core.activity_gaps import ActivityGapReport, find_activity_gaps, session_intervals
from core.activitywatch import collect_activitywatch_status
from core.presence_bracketing import (
    BracketingResult,
    apply_presence_bracketing,
    presence_bracket_cap_minutes,
    presence_bracketing_enabled,
)
from core.project_hours import (
    build_project_reports_from_sessions,
    fold_authorship_brackets_into_presence,
)
from core.presence_sources import collect_presence_comparators
from core.sources import AI_SOURCES, CURSOR_CHECKPOINTS_SOURCE, GIT_COMMITS_SOURCE, SOURCE_ORDER, WORKLOG_SOURCE
from core.calibration.reconciliation import evaluate_reconciliation
from core.git_totals import compute_git_project_totals
from collectors.git_commits import git_commits_collector_status
from outputs import narrative as narrative_output
from outputs import terminal as terminal_output

REPO_ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
LOCAL_TZ = datetime.now().astimezone().tzinfo or timezone.utc
UNCATEGORIZED = "Uncategorized"
LOGGER = logging.getLogger(__name__)


def _want_log(args: argparse.Namespace) -> bool:
    return not getattr(args, "quiet", False)


CURSOR_CHECKPOINTS_DIR = (
    HOME
    / "Library"
    / "Application Support"
    / "Cursor"
    / "User"
    / "globalStorage"
    / "anysphere.cursor-commits"
    / "checkpoints"
)
CODEX_IDE_SESSION_INDEX = HOME / ".codex" / "session_index.jsonl"


@dataclass
class ReportPayload:
    dt_from: datetime
    dt_to: datetime
    profiles: List[Dict[str, Any]]
    config_path: Optional[Path]
    worklog_path: Path
    all_events: List[Dict[str, Any]]
    included_events: List[Dict[str, Any]]
    grouped: Dict[str, Any]
    overall_days: Dict[str, Any]
    project_reports: Dict[str, Any]
    screen_time_days: Optional[Dict[str, float]]
    collector_status: Dict[str, Dict[str, Any]]
    args: argparse.Namespace
    source_strategy_effective: str
    timelog_project_totals: Dict[str, float] = field(default_factory=dict)
    # The day span the lifetime totals actually cover; None when the cache is
    # empty. Carried so no renderer has to guess, and so the figure can never be
    # shown as "all time" over a store that prunes (GH-537).
    lifetime_window: Optional[Tuple[str, str]] = None
    git_project_totals: Dict[str, float] = field(default_factory=dict)
    presence_estimated: PresenceEstimatedResult = field(
        default_factory=lambda: PresenceEstimatedResult({}, {}, 0.0)
    )
    presence_edge_gaps: EdgeGapReport = field(default_factory=EdgeGapReport)
    presence_bracketing: BracketingResult = field(default_factory=BracketingResult)
    activity_gaps: ActivityGapReport = field(default_factory=ActivityGapReport)

def _event_key(event: Dict[str, Any]) -> Any:
    return core_event_key(event, UNCATEGORIZED)


def _dedupe_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return core_dedupe_events(events, _event_key)


def _classify_project(text: str, profiles: List[Dict[str, Any]]) -> str:
    return core_domain.classify_project(text, profiles, UNCATEGORIZED)


def _make_event(
    source: str, ts: Any, detail: str, project: str, anchors: dict | None = None
) -> Dict[str, Any]:
    return core_make_event(source, ts, detail, project, UNCATEGORIZED, anchors=anchors)


def _get_date_range(date_from: Optional[str], date_to: Optional[str]):
    return core_get_date_range(date_from, date_to, LOCAL_TZ)


def default_invoice_pdf_path(dt_to: datetime) -> Path:
    local_date = dt_to.astimezone(LOCAL_TZ).date().isoformat()
    return REPO_ROOT / "output" / "pdf" / f"timelog-invoice-{local_date}.pdf"


def _compute_sessions(entries: List[Dict[str, Any]], gap_minutes: int = 15):
    return core_domain.compute_sessions(entries, gap_minutes)


def _session_duration_hours(
    session_events: List[Dict[str, Any]],
    start_ts: Any,
    end_ts: Any,
    min_session_minutes: int,
    min_session_passive_minutes: int,
):
    return core_domain.session_duration_hours(
        session_events,
        start_ts,
        end_ts,
        min_session_minutes,
        min_session_passive_minutes,
        AI_SOURCES,
    )


def _billable_total_hours(raw_hours: float, unit: float) -> float:
    return core_domain.billable_total_hours(raw_hours, unit)


def _estimate_hours_by_day(
    days: Dict[str, Any],
    gap_minutes: int,
    min_session_minutes: int,
    min_session_passive_minutes: int,
):
    return core_estimate_hours_by_day(
        days,
        gap_minutes=gap_minutes,
        min_session_minutes=min_session_minutes,
        min_session_passive_minutes=min_session_passive_minutes,
        compute_sessions_fn=_compute_sessions,
        session_duration_hours_fn=_session_duration_hours,
        classify_attendance_fn=core_domain.classify_attendance,
    )


def estimate_hours_by_day(
    days: Dict[str, Any],
    gap_minutes: int = 15,
    min_session_minutes: int = 15,
    min_session_passive_minutes: int = 5,
):
    """Aggregate per-day hours using the same session rules as the CLI report."""
    return _estimate_hours_by_day(
        days,
        gap_minutes=gap_minutes,
        min_session_minutes=min_session_minutes,
        min_session_passive_minutes=min_session_passive_minutes,
    )


def _group_by_day(events: List[Dict[str, Any]], exclude_keywords: Optional[List[str]] = None):
    return core_group_by_day(events, local_tz=LOCAL_TZ, exclude_keywords=exclude_keywords)


def group_by_day(events: List[Dict[str, Any]], exclude_keywords=None):
    """Group events by local calendar day (same behavior as the CLI report)."""
    return _group_by_day(events, exclude_keywords=exclude_keywords)


def _print_source_summary(events: List[Dict[str, Any]]) -> None:
    terminal_output.print_source_summary(events, SOURCE_ORDER)


def _print_weekly(project_reports: Dict[str, Any]) -> None:
    from core.analytics_weekly import pivot_hours_by_week_project

    terminal_output.print_weekly_pivot(pivot_hours_by_week_project(project_reports))


def _print_report(
    overall_days: Dict[str, Any],
    project_reports: Dict[str, Any],
    screen_time_days: Optional[Dict[str, float]],
    profiles: List[Dict[str, Any]],
    args: argparse.Namespace,
    config_path: Optional[Path],
    timelog_project_totals: Optional[Dict[str, float]] = None,
    git_project_totals: Optional[Dict[str, float]] = None,
    presence_estimated: Optional[PresenceEstimatedResult] = None,
    presence_edge_gaps: Optional[EdgeGapReport] = None,
    presence_bracketing: Optional[BracketingResult] = None,
    billable_raw_by_project: Optional[Dict[str, float]] = None,
    reported_billing: bool = False,
    lifetime_window: Optional[Tuple[str, str]] = None,
) -> None:
    terminal_output.print_report(
        overall_days=overall_days,
        project_reports=project_reports,
        screen_time_days=screen_time_days,
        profiles=profiles,
        args=args,
        config_path=config_path,
        local_tz=LOCAL_TZ,
        source_order=SOURCE_ORDER,
        uncategorized=UNCATEGORIZED,
        session_duration_hours_fn=_session_duration_hours,
        billable_total_hours_fn=_billable_total_hours,
        timelog_project_totals=timelog_project_totals,
        git_project_totals=git_project_totals,
        presence_estimated=presence_estimated,
        presence_edge_gaps=presence_edge_gaps,
        presence_bracketing=presence_bracketing,
        billable_raw_by_project=billable_raw_by_project,
        reported_billing=reported_billing,
        lifetime_window=lifetime_window,
    )


def _print_narrative(
    overall_days: Dict[str, Any],
    project_reports: Dict[str, Any],
    included_events: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
) -> None:
    lines = narrative_output.build_narrative_lines(
        overall_days,
        project_reports,
        included_events,
        UNCATEGORIZED,
        SOURCE_ORDER,
        dt_from,
        dt_to,
    )
    narrative_output.print_executive_narrative(lines)


def run_timelog_report(
    config_path: str,
    date_from: Optional[str],
    date_to: Optional[str],
    options: Union[argparse.Namespace, TimelogRunOptions, Dict[str, Any]],
) -> ReportPayload:
    context = build_run_context(
        config_path=config_path,
        date_from=date_from,
        date_to=date_to,
        options=options,
        local_tz=LOCAL_TZ,
        repo_root=runtime_workspace_root(),
        as_run_options_fn=as_run_options,
        get_date_range_fn=_get_date_range,
        load_profiles_fn=load_profiles,
        resolve_worklog_path_fn=core_resolve_worklog_path,
        want_log_fn=_want_log,
    )
    args = context.args
    dt_from = context.dt_from
    dt_to = context.dt_to
    profiles = context.profiles
    loaded_config_path = context.loaded_config_path
    worklog_path = context.worklog_path
    classify_fn = resolve_attribution_classify_fn(
        str(getattr(as_run_options(options), "attribution_classifier", "v1") or "v1"),
        fallback=UNCATEGORIZED,
        v1_fn=_classify_project,
    )
    all_events, collector_status = collect_runtime_events(
        context=context,
        home=HOME,
        local_tz=LOCAL_TZ,
        chrome_epoch_delta_us=CHROME_EPOCH_DELTA_US,
        uncategorized=UNCATEGORIZED,
        cursor_checkpoints_dir=CURSOR_CHECKPOINTS_DIR,
        codex_ide_session_index=CODEX_IDE_SESSION_INDEX,
        worklog_source=WORKLOG_SOURCE,
        cursor_checkpoints_source=CURSOR_CHECKPOINTS_SOURCE,
        classify_project_fn=classify_fn,
        make_event_fn=_make_event,
    )

    # No ``home=``: HOME is where *sources* are read from, while the evidence
    # store is the Gittan data dir, which ``$GITTAN_HOME`` may move. Pinning it to
    # HOME made a sandboxed run replay the operator's real evidence (GH-549).
    from core.evidence_store import maybe_replay
    all_events = maybe_replay(
        all_events, args=args, dt_from=dt_from, dt_to=dt_to, local_tz=LOCAL_TZ,
        profiles=profiles, classify=classify_fn, collector_status=collector_status,
    )

    # Live collectors do not set device; stamp this host so multi-device days
    # (live + replayed phone ledger) can show distinct labels. Capture/import
    # rows already carry provenance and are left alone.
    from core.device_labels import ensure_live_device
    from core.session_capture import device_name

    all_events = ensure_live_device(all_events, device_name())

    # A session the operator has explicitly bound to a project wins over whatever
    # the text matched. Applied after replay so restored evidence is bound too.
    from core.intent_store import apply_intents

    all_events, _intent_changed = apply_intents(all_events)  # data dir, not read-home (GH-549)

    # Work in a repository no profile claims still has an identity: collectors
    # already resolved the git remote to owner/repo before classification ran.
    # Applied last, so a declared profile and an explicit intent both keep their
    # answer and only what would have been Uncategorized is derived. Nothing is
    # written — config gains no new writer (GH-527, guarded by #406).
    from core.derived_attribution import apply_derived_attribution

    all_events = apply_derived_attribution(all_events, uncategorized=UNCATEGORIZED)

    screen_time_days, timely_memory_spans = collect_presence_comparators(
        args=args,
        dt_from=dt_from,
        dt_to=dt_to,
        collector_status=collector_status,
        home=HOME,
        local_tz=LOCAL_TZ,
        want_log_fn=_want_log,
    )

    agg = aggregate_report(
        all_events=all_events,
        args=args,
        profiles=profiles,
        uncategorized=UNCATEGORIZED,
        dedupe_events_fn=_dedupe_events,
        filter_included_events_fn=filter_included_events,
        group_by_day_fn=lambda events, exclude: _group_by_day(events, exclude_keywords=exclude),
        estimate_hours_by_day_fn=lambda days, gap, min_s, min_p: estimate_hours_by_day(
            days,
            gap_minutes=gap,
            min_session_minutes=min_s,
            min_session_passive_minutes=min_p,
        ),
    )

    agg = _apply_invoice_calibration_if_requested(
        agg=agg,
        args=args,
        profiles=profiles,
        dt_to=dt_to,
    )

    # Lifetime hours per project, summed from the observed cache (GH-537). The
    # column withdrawn in GH-146 was worklog-only and read *lower* than the
    # all-source period Hours beside it, which is what eroded trust — the number
    # was fine, the label invited a comparison it could not support. This one is
    # all-source and is labelled by the window it actually covers.
    #
    # No collector runs here: the cache already holds per-day totals, so this is a
    # sum over data on disk (~2ms over six months) rather than a re-scan. The
    # cache exists because source logs rotate; reading it is what makes a lifetime
    # answer possible at all, not merely faster.
    # No ``home=``: the write side (``core/report_cli.py``) resolves the cache
    # ambiently, so pinning the read to ``HOME`` made a run with ``$GITTAN_HOME``
    # set report lifetime hours from a cache it was not writing to (GH-549).
    timelog_totals, lifetime_window = observed_lifetime_hours()

    git_totals: Dict[str, float] = {}
    # The --git comparison column has a row of its own only when it is asked for and
    # commits are not already counted as work (collectors/local_commits.py).
    if getattr(args, "git_source", False) and not collector_status.get(GIT_COMMITS_SOURCE, {}).get("enabled"):
        collector_status[GIT_COMMITS_SOURCE] = git_commits_collector_status(
            profiles,
            local_tz=LOCAL_TZ,
            dt_from=dt_from,
            dt_to=dt_to,
            git_enabled=True,
            make_event_fn=_make_event,
            source_name=GIT_COMMITS_SOURCE,
        )
    if getattr(args, "git_source", False):
        git_totals = compute_git_project_totals(
            profiles=profiles,
            local_tz=LOCAL_TZ,
            make_event_fn=_make_event,
            ai_sources=AI_SOURCES,
            dt_from=dt_from,
            dt_to=dt_to,
            gap_minutes=args.gap_minutes,
            min_session_minutes=args.min_session,
            min_session_passive_minutes=args.min_session_passive,
        )

    # GH-332 Slice 1: measure adjacent presence at session edges (no hour changes).
    presence_edge_gaps = measure_session_edge_gaps(
        agg.overall_days,
        timely_memory_spans,
        presence_source="Timely Memory",
        edge_cap_minutes=presence_bracket_cap_minutes(args),
    )

    # GH-332 Slice 2: optionally stretch sessions into capped adjacent presence.
    bracketing = BracketingResult()
    if presence_bracketing_enabled(args):
        bracketing = apply_presence_bracketing(
            agg.overall_days,
            timely_memory_spans,
            session_duration_hours_fn=_session_duration_hours,
            min_session_minutes=args.min_session,
            min_session_passive_minutes=args.min_session_passive,
            edge_cap_minutes=presence_bracket_cap_minutes(args),
        )
        if bracketing.applied and bracketing.overall_days is not None:
            project_reports = build_project_reports_from_sessions(
                bracketing.overall_days,
                session_duration_hours_fn=core_domain.session_duration_hours,
                min_session_minutes=args.min_session,
                min_session_passive_minutes=args.min_session_passive,
                gap_minutes=args.gap_minutes,
            )
            fold_authorship_brackets_into_presence(
                project_reports,
                bracketing.overall_days,
                bracketing.sessions or [],
                session_duration_hours_fn=core_domain.session_duration_hours,
                min_session_minutes=args.min_session,
                min_session_passive_minutes=args.min_session_passive,
                gap_minutes=args.gap_minutes,
            )
            agg = AggregationResult(
                all_events=agg.all_events,
                included_events=agg.included_events,
                grouped=agg.grouped,
                overall_days=bracketing.overall_days,
                project_reports=project_reports,
            )

    # Opt-in: list time at the computer that no session covers. Compared with every
    # collected event, so a project filter does not turn other work into gaps.
    activity_gaps = ActivityGapReport()
    activity = collect_activitywatch_status(
        args=args,
        dt_from=dt_from,
        dt_to=dt_to,
        collector_status=collector_status,
        home=HOME,
        local_tz=LOCAL_TZ,
    )
    if activity is not None and activity.spans:
        every_session = estimate_hours_by_day(
            _group_by_day(agg.all_events),
            gap_minutes=args.gap_minutes,
            min_session_minutes=args.min_session,
            min_session_passive_minutes=args.min_session_passive,
        )
        activity_gaps = find_activity_gaps(
            activity,
            session_intervals(
                every_session,
                lambda events, start, end: _session_duration_hours(
                    events, start, end, args.min_session, args.min_session_passive
                ),
            ),
            local_tz=LOCAL_TZ,
        )

    presence_estimated = compute_presence_estimated(
        agg.overall_days,
        agg.project_reports,
        screen_time_days,
        session_gap_minutes=args.gap_minutes,
    )

    return ReportPayload(
        dt_from=dt_from,
        dt_to=dt_to,
        profiles=profiles,
        config_path=loaded_config_path,
        worklog_path=worklog_path,
        all_events=agg.all_events,
        included_events=agg.included_events,
        grouped=agg.grouped,
        overall_days=agg.overall_days,
        project_reports=agg.project_reports,
        screen_time_days=screen_time_days,
        collector_status=collector_status,
        args=args,
        source_strategy_effective=context.source_strategy_effective,
        timelog_project_totals=timelog_totals,
        lifetime_window=lifetime_window,
        git_project_totals=git_totals,
        presence_estimated=presence_estimated,
        presence_edge_gaps=presence_edge_gaps,
        presence_bracketing=bracketing,
        activity_gaps=activity_gaps,
    )


def _apply_invoice_calibration_if_requested(
    *,
    agg: AggregationResult,
    args: argparse.Namespace,
    profiles: List[Dict[str, Any]],
    dt_to: datetime,
) -> AggregationResult:
    invoice_mode = str(getattr(args, "invoice_mode", "baseline") or "baseline").strip().lower()
    invoice_truth_path = str(getattr(args, "invoice_ground_truth", "") or "").strip()
    if invoice_mode != "calibrated-a" or not invoice_truth_path:
        return agg
    truth_path = Path(invoice_truth_path).expanduser()
    if not truth_path.is_file():
        return agg
    try:
        truth = json.loads(truth_path.read_text(encoding="utf-8"))
        project_truth = {str(k): float(v) for k, v in (truth.get("projects") or {}).items()}
        invoice_groups = truth.get("invoice_groups") or {}
        if not project_truth:
            return agg
        report_like = SimpleNamespace(
            included_events=agg.all_events,
            project_reports=agg.project_reports,
            profiles=profiles,
            args=args,
        )
        reconciliation = evaluate_reconciliation(
            report_like,
            project_truth,
            invoice_groups={str(k): v for k, v in invoice_groups.items()} if invoice_groups else None,
        )
        calibrated = {
            str(row["project"]): float(row["predicted_hours"])
            for row in reconciliation.get("rows", {}).get("A", [])
            if str(row.get("project", "")).strip()
        }
        if not calibrated:
            return agg
        day_key = dt_to.astimezone(LOCAL_TZ).date().isoformat()
        adjusted = dict(agg.project_reports)
        for project_name, predicted_hours in calibrated.items():
            adjusted[project_name] = {
                day_key: {"sessions": [], "entries": [], "hours": float(predicted_hours)}
            }
        return AggregationResult(
            all_events=agg.all_events,
            included_events=agg.included_events,
            grouped=agg.grouped,
            overall_days=agg.overall_days,
            project_reports=adjusted,
        )
    except (json.JSONDecodeError, OSError, TypeError, ValueError) as exc:
        # Keep baseline report behavior if calibration input is invalid.
        LOGGER.warning("Invoice calibration disabled due to invalid input: %s", exc)
        return agg
