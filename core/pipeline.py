"""Pipeline helpers for collecting events from all enabled sources."""

from __future__ import annotations

from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Dict, List, Optional, Tuple

from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn

from collectors.figma import detect_figma_settings
from collectors.lovable_desktop import (
    lovable_desktop_has_storage_signals,
    lovable_desktop_history_candidates,
)
from collectors.vscode_fork import enrich_ide_collector_versions


def _run_collector(spec: Any, profiles, dt_from, dt_to, stored_days: Any = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """One source's events and status. ``seconds`` says how long it took, also when it failed."""
    started = perf_counter()
    try:
        if stored_days is not None:
            events = stored_days.collect(spec.name, spec.collector, profiles, dt_from, dt_to)
        else:
            events = spec.collector(profiles, dt_from, dt_to)
        status = {"enabled": True, "reason": getattr(events, "note", "") or spec.reason or "", "events": len(events)}
    except Exception as exc:
        events = []
        # `failed` tells a source that broke from one the person switched off.
        status = {"enabled": False, "failed": True, "reason": f"collector error: {exc}", "events": 0}
    return events, {**status, "seconds": round(perf_counter() - started, 3)}


def collect_all_events(
    profiles,
    dt_from,
    dt_to,
    args: Any,
    worklog_paths: Path | list[Path],
    *,
    home: Path,
    chrome_history_path_fn: Callable,
    detect_mail_root_fn: Callable,
    safari_source_enabled_fn: Optional[Callable] = None,
    build_collector_specs_fn: Callable,
    collect_claude_code: Callable,
    collect_claude_desktop: Callable,
    collect_claude_desktop_code: Callable,
    collect_claude_ai_urls: Callable,
    collect_gemini_web_urls: Callable,
    collect_chrome: Callable,
    collect_safari: Optional[Callable] = None,
    collect_lovable_desktop: Callable,
    collect_gemini_cli: Callable,
    collect_copilot_cli: Callable,
    collect_cursor: Callable,
    collect_antigravity: Callable,
    collect_windsurf: Callable,
    collect_vscode: Callable,
    collect_cursor_checkpoints: Callable,
    collect_codex_ide: Callable,
    collect_apple_mail: Callable,
    collect_worklog: Callable,
    collect_github: Callable,
    collect_toggl: Callable,
    collect_calendar: Callable,
    collect_slack: Optional[Callable] = None,
    collect_zed: Callable,
    collect_conductor: Callable,
    collect_cloud_sessions: Optional[Callable] = None,
    collect_lovable_account: Optional[Callable] = None,
    collect_cloud_agents: Optional[Callable] = None,
    collect_teams: Optional[Callable] = None,
    collect_grok_bot: Optional[Callable] = None,
    collect_figma: Optional[Callable] = None,
    collect_local_commits: Optional[Callable] = None,
    calendar_has_selection: bool = False,
    stored_days: Any = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    all_events: List[Dict[str, Any]] = []
    collector_status: Dict[str, Dict[str, Any]] = {}
    chrome_history_exists = bool(chrome_history_path_fn(home))
    safari_enabled = False
    safari_reason: Optional[str] = None
    if safari_source_enabled_fn is not None:
        safari_enabled, safari_reason, _safari_path = safari_source_enabled_fn(args, home)
    lovable_desktop_history_exists = bool(lovable_desktop_history_candidates(home))
    lovable_desktop_usable = lovable_desktop_history_exists or lovable_desktop_has_storage_signals(
        home
    )
    mail_root, mail_msg = detect_mail_root_fn(home)
    figma_settings, _figma_status = detect_figma_settings(home)
    collectors = build_collector_specs_fn(
        args,
        worklog_paths,
        chrome_history_exists=chrome_history_exists,
        safari_enabled=safari_enabled,
        safari_reason=safari_reason,
        lovable_desktop_history_exists=lovable_desktop_usable,
        mail_root=mail_root,
        mail_msg=mail_msg,
        collect_claude_code=collect_claude_code,
        collect_claude_desktop=collect_claude_desktop,
        collect_claude_desktop_code=collect_claude_desktop_code,
        collect_claude_ai_urls=collect_claude_ai_urls,
        collect_gemini_web_urls=collect_gemini_web_urls,
        collect_chrome=collect_chrome,
        collect_safari=collect_safari,
        collect_lovable_desktop=collect_lovable_desktop,
        collect_gemini_cli=collect_gemini_cli,
        collect_copilot_cli=collect_copilot_cli,
        collect_cursor=collect_cursor,
        collect_antigravity=collect_antigravity,
        collect_windsurf=collect_windsurf,
        collect_vscode=collect_vscode,
        collect_cursor_checkpoints=collect_cursor_checkpoints,
        collect_codex_ide=collect_codex_ide,
        collect_apple_mail=collect_apple_mail,
        collect_worklog=collect_worklog,
        collect_github=collect_github,
        collect_toggl=collect_toggl,
        collect_calendar=collect_calendar,
        collect_slack=collect_slack,
        collect_zed=collect_zed,
        collect_conductor=collect_conductor,
        collect_cloud_sessions=collect_cloud_sessions,
        collect_lovable_account=collect_lovable_account,
        collect_cloud_agents=collect_cloud_agents,
        collect_teams=collect_teams,
        collect_grok_bot=collect_grok_bot,
        collect_figma=collect_figma,
        collect_local_commits=collect_local_commits,
        home=home,
        calendar_has_selection=calendar_has_selection,
        figma_local_ready=figma_settings is not None,
    )
    total_collectors = len(collectors)
    quiet = getattr(args, "quiet", False)

    if quiet:
        for spec in collectors:
            name = spec.name
            if not spec.enabled:
                collector_status[name] = {
                    "enabled": False,
                    "reason": spec.reason,
                    "events": 0,
                }
                continue
            events, collector_status[name] = _run_collector(spec, profiles, dt_from, dt_to, stored_days)
            all_events.extend(events)
        enrich_ide_collector_versions(collector_status, home)
        return all_events, collector_status

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        transient=True,
        # Manual refresh only: the default background refresh thread wakes
        # every 1/refresh_per_second and re-checks console.is_terminal (an
        # uncached isatty() call) each time — under some terminal/Python
        # combinations that lock contention dominates wall time on a fast
        # collector loop. We refresh explicitly at each step instead.
        auto_refresh=False,
    ) as progress:
        task = progress.add_task("[cyan]Scanning sources...", total=total_collectors)
        for spec in collectors:
            name = spec.name
            enabled = spec.enabled
            reason = spec.reason

            progress.update(task, description=f"[cyan]Scanning {name}...", refresh=True)

            if not enabled:
                collector_status[name] = {
                    "enabled": False,
                    "reason": reason,
                    "events": 0,
                }
                progress.advance(task)
                continue

            events, collector_status[name] = _run_collector(spec, profiles, dt_from, dt_to, stored_days)
            all_events.extend(events)

            progress.advance(task)

    enrich_ide_collector_versions(collector_status, home)
    return all_events, collector_status
