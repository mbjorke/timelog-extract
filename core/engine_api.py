"""Stable engine API intended for extension callers.

This module provides a narrow, pure(ish) service boundary that returns the
versioned truth payload as a plain dict. The extension should depend on this
module rather than CLI or output modules.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any, Dict, Optional, Union

from core.cli import TimelogRunOptions
from core.report_invoice import generate_invoice_pdf
from core.report_service import (
    _session_duration_hours,
    run_timelog_report,
)
from core.truth_payload import build_truth_payload


def _payload_from_report(report) -> Dict[str, Any]:
    cfg = str(report.config_path) if report.config_path else ""
    try:
        # Silent-source watchdog (GH-366): mark flatlined sources in
        # collector_status so extension callers can surface the anomaly.
        from core.source_liveness import apply_silent_source_watchdog

        apply_silent_source_watchdog(report)
    except Exception:  # noqa: BLE001 - watchdog is advisory, never fatal
        logging.getLogger(__name__).debug(
            "silent-source watchdog skipped", exc_info=True
        )
    return build_truth_payload(
        overall_days=report.overall_days,
        project_reports=report.project_reports,
        included_events=report.included_events,
        collector_status=report.collector_status,
        screen_time_days=report.screen_time_days,
        presence_estimated=report.presence_estimated,
        presence_edge_gaps=report.presence_edge_gaps,
        presence_bracketing=report.presence_bracketing,
        activity_gaps=report.activity_gaps,
        dt_from=report.dt_from,
        dt_to=report.dt_to,
        worklog_path=str(report.worklog_path),
        config_path=cfg,
        gap_minutes=report.args.gap_minutes,
        min_session_minutes=report.args.min_session,
        min_session_passive_minutes=report.args.min_session_passive,
        session_duration_hours_fn=_session_duration_hours,
        chrome_raw=bool(getattr(report.args, "chrome_raw", False)),
        source_strategy_requested=getattr(report.args, "source_strategy", "auto"),
        source_strategy_effective=getattr(report.args, "source_strategy_effective", "balanced"),
        primary_source=getattr(report.args, "primary_source", "balanced"),
        worklog_paths=list(getattr(report.args, "worklog_paths", []) or []),
    )


def run_report_payload(
    config_path: str,
    date_from: Optional[str],
    date_to: Optional[str],
    options: Union[argparse.Namespace, TimelogRunOptions, Dict[str, Any]],
) -> Dict[str, Any]:
    """Run extraction and return a JSON-serializable truth payload dict."""
    report = run_timelog_report(config_path, date_from, date_to, options)
    return _payload_from_report(report)


def run_report_json(
    config_path: str,
    date_from: Optional[str],
    date_to: Optional[str],
    options: Union[argparse.Namespace, TimelogRunOptions, Dict[str, Any]],
) -> Dict[str, Any]:
    """Back-compat alias for callers that expect a JSON-ish return."""
    return run_report_payload(config_path, date_from, date_to, options)


def run_report_with_optional_pdf(
    config_path: str,
    date_from: Optional[str],
    date_to: Optional[str],
    options: Union[argparse.Namespace, TimelogRunOptions, Dict[str, Any]],
    *,
    generate_pdf: bool = False,
    pdf_output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run report payload and optionally generate invoice PDF in one boundary call."""
    report = run_timelog_report(config_path, date_from, date_to, options)
    payload = _payload_from_report(report)
    out: Dict[str, Any] = {"payload": payload, "pdf_path": None}
    if generate_pdf:
        path_arg = Path(pdf_output_path).expanduser() if pdf_output_path else None
        pdf_path = generate_invoice_pdf(report, output_path=path_arg, options=options)
        out["pdf_path"] = str(pdf_path)
    return out

