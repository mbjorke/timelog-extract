"""Collector registry construction for report orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Optional

from collectors.figma import figma_source_enabled
from collectors.github import github_source_enabled
from collectors.slack import slack_source_enabled
from collectors.teams import teams_source_enabled
from collectors.toggl import toggl_source_enabled
from core.sources import (
    CLOUD_AGENTS_SOURCE,
    GIT_COMMITS_SOURCE,
    GROK_BOT_SOURCE,
    LOVABLE_ACCOUNT_SOURCE,
)


@dataclass
class CollectorSpec:
    name: str
    collector: Callable
    unit_label: str
    enabled: bool = True
    reason: Optional[str] = None


def _lovable_account_spec(collector: Callable) -> CollectorSpec:
    from collectors.lovable_account import lovable_account_enabled

    enabled, reason = lovable_account_enabled()
    return CollectorSpec(LOVABLE_ACCOUNT_SOURCE, collector, "prompts", enabled=enabled, reason=reason)


def _cloud_agents_spec(collector: Callable) -> CollectorSpec:
    from collectors.cloud_agents import cloud_agents_enabled

    enabled, reason = cloud_agents_enabled()
    return CollectorSpec(CLOUD_AGENTS_SOURCE, collector, "prompts", enabled=enabled, reason=reason)


def _grok_bot_spec(collector: Callable) -> CollectorSpec:
    from collectors.grok_bot import grok_bot_enabled
    from core.config import GittanHomeError, gittan_data_dir

    try:
        enabled, reason = grok_bot_enabled(Path.home(), gittan_data_dir())
    except GittanHomeError as exc:
        enabled, reason = False, str(exc)
    return CollectorSpec(GROK_BOT_SOURCE, collector, "messages", enabled=enabled, reason=reason)


def build_collector_specs(
    args: Any,
    worklog_paths: Path | list[Path],
    *,
    chrome_history_exists: bool,
    safari_enabled: bool = False,
    safari_reason: Optional[str] = None,
    lovable_desktop_history_exists: bool,
    mail_root: Optional[Path],
    mail_msg: str,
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
    home: Optional[Path] = None,
    calendar_has_selection: bool = False,
    figma_local_ready: bool = False,
) -> List[CollectorSpec]:
    chrome_enabled = getattr(args, "chrome_source", "on") == "on"
    mail_mode = getattr(args, "mail_source", "auto")
    # auto + missing mail_root: quietly disable, but keep the specific detect reason
    # (not the generic consent/off message). Explicit off still uses consent wording.
    if mail_mode == "off":
        mail_enabled = False
        mail_reason: Optional[str] = "Consent/source setting disabled"
    elif mail_mode == "auto" and mail_root is None:
        mail_enabled = False
        mail_reason = mail_msg
    else:
        # "on", or "auto" with a detected root
        mail_enabled = True
        mail_reason = None if mail_root is not None else mail_msg
    gh_enabled, gh_reason = github_source_enabled(args)
    toggl_enabled, toggl_reason = toggl_source_enabled(args)
    slack_enabled, slack_reason = slack_source_enabled(args)
    calendar_enabled = getattr(args, "calendar_source", "off") == "on"
    if not calendar_enabled:
        calendar_reason: Optional[str] = "Consent/source setting disabled"
    elif not calendar_has_selection:
        calendar_reason = "No calendars selected (set --calendar-names)"
    else:
        calendar_reason = None
    teams_enabled, teams_reason = teams_source_enabled(args, home=home)

    return [
        CollectorSpec("Claude Code CLI", collect_claude_code, "events"),
        CollectorSpec("Claude Desktop", collect_claude_desktop, "events"),
        CollectorSpec("Claude Desktop (Code)", collect_claude_desktop_code, "events"),
        CollectorSpec("Claude.ai (specific URLs)", collect_claude_ai_urls, "visits"),
        CollectorSpec("Gemini (web, specific URLs)", collect_gemini_web_urls, "visits"),
        CollectorSpec(
            "Chrome",
            lambda profiles, start, end: collect_chrome(
                profiles, start, end, collapse_minutes=args.chrome_collapse_minutes
            ),
            "visits",
            enabled=chrome_enabled,
            reason="Consent/source setting disabled"
            if not chrome_enabled
            else (None if chrome_history_exists else "Chrome history database not found"),
        ),
        *(
            [
                CollectorSpec(
                    "Safari",
                    lambda profiles, start, end: collect_safari(
                        profiles,
                        start,
                        end,
                        collapse_minutes=getattr(args, "chrome_collapse_minutes", 12),
                    ),
                    "visits",
                    enabled=safari_enabled,
                    reason=safari_reason,
                )
            ]
            if collect_safari is not None
            else []
        ),
        CollectorSpec(
            "Lovable (desktop)",
            collect_lovable_desktop,
            "visits",
            enabled=chrome_enabled,
            reason="Consent/source setting disabled"
            if not chrome_enabled
            else (
                None
                if lovable_desktop_history_exists
                else "Lovable Desktop history database not found"
            ),
        ),
        CollectorSpec("Gemini CLI", collect_gemini_cli, "events"),
        CollectorSpec("GitHub Copilot CLI", collect_copilot_cli, "events"),
        CollectorSpec("Cursor", collect_cursor, "events"),
        CollectorSpec("Cursor checkpoints", collect_cursor_checkpoints, "events"),
        CollectorSpec("Antigravity", collect_antigravity, "events"),
        CollectorSpec("Devin Desktop", collect_windsurf, "events"),
        CollectorSpec("VS Code", collect_vscode, "events"),
        CollectorSpec("Codex IDE (OpenAI ~/.codex)", collect_codex_ide, "sessions"),
        CollectorSpec(
            "Apple Mail",
            lambda profiles, start, end: collect_apple_mail(
                profiles, start, end, default_email=args.email
            ),
            "mail",
            enabled=mail_enabled,
            reason=mail_reason,
        ),
        CollectorSpec(
            "TIMELOG.md",
            lambda profiles, start, end: collect_worklog(worklog_paths, start, end, profiles),
            "timestamps",
        ),
        CollectorSpec(
            "GitHub",
            collect_github,
            "events",
            enabled=gh_enabled,
            reason=gh_reason,
        ),
        CollectorSpec(
            "Toggl",
            collect_toggl,
            "events",
            enabled=toggl_enabled,
            reason=toggl_reason,
        ),
        *(
            [
                CollectorSpec(
                    "Slack",
                    collect_slack,
                    "messages",
                    enabled=slack_enabled,
                    reason=slack_reason,
                )
            ]
            if collect_slack is not None
            else []
        ),
        CollectorSpec(
            "Calendar",
            collect_calendar,
            "events",
            enabled=calendar_enabled and calendar_has_selection,
            reason=calendar_reason,
        ),
        *(
            [
                CollectorSpec(
                    "Microsoft Teams",
                    collect_teams,
                    "events",
                    enabled=teams_enabled,
                    reason=teams_reason,
                )
            ]
            if collect_teams is not None
            else []
        ),
        CollectorSpec("Zed", collect_zed, "events"),
        CollectorSpec("Conductor", collect_conductor, "events"),
        *(
            [CollectorSpec("Claude Code (cloud)", collect_cloud_sessions, "events")]
            if collect_cloud_sessions is not None
            else []
        ),
        *([_lovable_account_spec(collect_lovable_account)] if collect_lovable_account is not None else []),
        *([_cloud_agents_spec(collect_cloud_agents)] if collect_cloud_agents is not None else []),
        *([_grok_bot_spec(collect_grok_bot)] if collect_grok_bot is not None else []),
        *(
            [_figma_spec(args, collect_figma, figma_local_ready)]
            if collect_figma is not None
            else []
        ),
        *([_local_commits_spec(args, collect_local_commits)] if collect_local_commits is not None else []),
    ]


def _local_commits_spec(args: Any, collector: Callable) -> CollectorSpec:
    from collectors.local_commits import OFF_REASON, local_commits_enabled

    enabled = local_commits_enabled(getattr(args, "projects_config", None))
    return CollectorSpec(GIT_COMMITS_SOURCE, collector, "commits", enabled=enabled, reason=None if enabled else OFF_REASON)


def _figma_spec(args: Any, collector: Callable, local_ready: bool) -> CollectorSpec:
    enabled, reason = figma_source_enabled(args, local_ready=local_ready)
    return CollectorSpec("Figma", collector, "events", enabled=enabled, reason=reason)
