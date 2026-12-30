"""Doctor source checking rows for GitHub, Toggl, and Jira (extracted from cli_doctor_sources_projects.py)."""

from __future__ import annotations

import argparse
import os
from types import SimpleNamespace

from rich import markup
from rich.table import Table

from collectors.figma import detect_figma_settings, figma_source_enabled, resolve_figma_token
from collectors.github import (
    DEFAULT_GITHUB_API_BASE,
    resolve_github_api_base,
    resolve_github_usernames,
)
from collectors.jira import jira_site_label, jira_sync_enabled, resolve_jira_credentials
from collectors.slack import detect_slack_desktop, resolve_slack_token, slack_source_enabled
from collectors.toggl import (
    resolve_toggl_workspace_id,
    toggl_source_enabled,
    toggl_sync_enabled,
)
from core.github_accounts import stored_token
from core.setup_github_env import probe_gh_cli_auth
from outputs.terminal_theme import NA_ICON, OK_ICON, STYLE_MUTED, WARN_ICON


def normalize_doctor_tri_state_mode(value: str, param_hint: str) -> str:
    import typer

    mode = (value or "auto").strip().lower()
    if mode not in {"auto", "on", "off"}:
        raise typer.BadParameter("Expected one of: auto, on, off", param_hint=param_hint)
    return mode


def _format_github_users(users: list[str]) -> str:
    if len(users) == 1:
        return f"user '{users[0]}'"
    shown = users[:3]
    tail = f", +{len(users) - 3} more" if len(users) > 3 else ""
    return f"{len(users)} users ({', '.join(shown)}{tail})"


def _github_api_base_warning(api_base: str) -> str:
    lowered = api_base.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return "; warning: GITHUB_API_BASE_URL should start with http:// or https://"
    is_default = api_base.rstrip("/") == DEFAULT_GITHUB_API_BASE.rstrip("/")
    if not is_default and "/api/v3" not in lowered:
        return "; warning: enterprise hosts usually need /api/v3"
    return ""


def add_github_doctor_row(
    table: Table,
    gh_mode: str,
    github_user: str | None,
    *,
    offline: bool = False,
) -> None:
    """
    Append a GitHub source status row to the provided doctor health-check table.
    
    Determines the effective GitHub user (from the explicit `github_user` argument or the
    `GITHUB_USER` environment variable) and whether a `GITHUB_TOKEN` is present, then adds
    one of three rows to `table`: disabled when `gh_mode` is "off", not configured when no
    user is available, or enabled for the resolved user with a note about token presence.
    
    Parameters:
        table (Table): The Rich table to append the status row to.
        gh_mode (str): The configured GitHub mode (e.g., "off" or "on"); "off" produces a disabled row.
        github_user (str | None): Optional explicit GitHub username to use instead of the `GITHUB_USER` env var.
        offline (bool): When True, skip the live `gh` CLI auth probe.
    """
    gh_users = resolve_github_usernames(SimpleNamespace(github_user=github_user))
    gh_token_present = bool((os.getenv("GITHUB_TOKEN") or "").strip())
    api_base = resolve_github_api_base()
    api_note = ""
    if api_base.rstrip("/") != DEFAULT_GITHUB_API_BASE.rstrip("/"):
        api_note = f"; API {api_base}"
    warn_note = _github_api_base_warning(api_base)
    if gh_mode == "off":
        table.add_row(
            "GitHub Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Disabled ({gh_mode}); enable with --github-source on[/{STYLE_MUTED}]",
        )
    elif not gh_users:
        table.add_row(
            "GitHub Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Not configured ({gh_mode}); set --github-user or GITHUB_USER[/{STYLE_MUTED}]",
        )
    else:
        own = sum(1 for user in gh_users if stored_token(user))
        if own:
            token_note = f"{own} of {len(gh_users)} with their own token (private repos included)"
        elif gh_token_present:
            token_note = "token present"
        elif offline:
            token_note = "no GITHUB_TOKEN env var (gh CLI auth check skipped: --offline)"
        else:
            gh_cli = probe_gh_cli_auth()
            if gh_cli.authenticated:
                token_note = (
                    "no GITHUB_TOKEN env var (gh CLI authenticated — "
                    "optional: export GITHUB_TOKEN=$(gh auth token))"
                )
            else:
                token_note = "no token (public API limits apply; run `gh auth login` for private repos)"
        user_note = _format_github_users(gh_users)
        table.add_row(
            "GitHub Source",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({gh_mode}) for {user_note} — {token_note}{api_note}{warn_note}[/{STYLE_MUTED}]",
        )


def add_gh_cli_doctor_row(table: Table, *, offline: bool = False) -> None:
    """Append GitHub CLI (`gh`) auth status — optional but needed for private repo discovery."""
    if offline:
        table.add_row(
            "GitHub CLI (gh)",
            NA_ICON,
            f"[{STYLE_MUTED}]Live auth check skipped (--offline)[/{STYLE_MUTED}]",
        )
        return
    gh_cli = probe_gh_cli_auth()
    if not gh_cli.installed:
        table.add_row(
            "GitHub CLI (gh)",
            NA_ICON,
            f"[{STYLE_MUTED}]Not installed (optional) — `brew install gh` for private repo listing[/{STYLE_MUTED}]",
        )
        return
    if not gh_cli.authenticated:
        table.add_row(
            "GitHub CLI (gh)",
            WARN_ICON,
            f"[{STYLE_MUTED}]Installed but not logged in — run `gh auth login`[/{STYLE_MUTED}]",
        )
        return
    login_note = f" as {gh_cli.login}" if gh_cli.login else ""
    table.add_row(
        "GitHub CLI (gh)",
        OK_ICON,
        f"[{STYLE_MUTED}]Authenticated{login_note}[/{STYLE_MUTED}]",
    )


def add_toggl_doctor_row(table: Table, toggl_source: str) -> None:
    """
    Append a Toggl source status row to the provided doctor health-check table.
    
    Determines Toggl enablement by calling `toggl_source_enabled` with the given `toggl_source`, checks presence of the `TOGGL_API_TOKEN` environment variable, and adds a single row describing whether the Toggl source is enabled (including token presence) or not configured (including the escaped reason when available).
    
    Parameters:
        table (Table): A Rich Table to which the status row will be appended.
        toggl_source (str): Identifier/name of the Toggl source to display in the status text.
    """
    toggl_enabled, toggl_reason = toggl_source_enabled(argparse.Namespace(toggl_source=toggl_source))
    from collectors.toggl import resolve_toggl_api_token

    toggl_token_present = bool(resolve_toggl_api_token(argparse.Namespace()))
    if toggl_enabled:
        token_note = "token present" if toggl_token_present else "no token"
        table.add_row(
            "Toggl Source",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({toggl_source}) — {token_note}[/{STYLE_MUTED}]",
        )
    else:
        escaped_reason = markup.escape(toggl_reason or "")
        table.add_row(
            "Toggl Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Not configured ({toggl_source}); {escaped_reason}[/{STYLE_MUTED}]",
        )


def add_toggl_sync_doctor_row(table: Table, toggl_sync: str) -> None:
    """
    Append a Toggl time-entry posting (sync) readiness row.

    Posting needs both an API token and a workspace id; this row reports whether
    `gittan toggl-sync` is ready to post, separate from the read-source row.
    """
    args = argparse.Namespace(toggl_sync=toggl_sync)
    enabled, reason = toggl_sync_enabled(args)
    if enabled:
        workspace_id = resolve_toggl_workspace_id(args)
        table.add_row(
            "Toggl Sync",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({toggl_sync}) — token + workspace {workspace_id}[/{STYLE_MUTED}]",
        )
    else:
        escaped_reason = markup.escape(reason or "")
        table.add_row(
            "Toggl Sync",
            NA_ICON,
            f"[{STYLE_MUTED}]Not configured ({toggl_sync}); {escaped_reason}[/{STYLE_MUTED}]",
        )


def add_jira_doctor_row(table: Table, jira_sync: str) -> None:
    """
    Append a Jira worklog sync status row to the provided doctor health-check table.

    Uses `jira_sync_enabled` for mode/credential gating and shows the configured site
    host when credentials are present (never the email or API token).
    """
    args = argparse.Namespace(jira_sync=jira_sync)
    jira_enabled, jira_reason = jira_sync_enabled(args)
    if jira_enabled:
        creds = resolve_jira_credentials(args)
        site = jira_site_label(creds.base_url) if creds else "configured"
        table.add_row(
            "Jira Sync",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({jira_sync}) — credentials present ({site})[/{STYLE_MUTED}]",
        )
    else:
        escaped_reason = markup.escape(jira_reason or "")
        table.add_row(
            "Jira Sync",
            NA_ICON,
            f"[{STYLE_MUTED}]Not configured ({jira_sync}); {escaped_reason}[/{STYLE_MUTED}]",
        )


def add_figma_doctor_row(table: Table, figma_source: str, home=None) -> None:
    """Append a Figma source status row. Never prints FIGMA_TOKEN."""
    from pathlib import Path

    args = argparse.Namespace(figma_source=figma_source)
    local_ready = False
    if home is not None:
        settings, _status = detect_figma_settings(Path(home))
        local_ready = settings is not None
    enabled, reason = figma_source_enabled(args, local_ready=local_ready)
    token_present = bool(resolve_figma_token(args))
    if enabled:
        bits = []
        if local_ready:
            bits.append("Desktop settings readable")
        bits.append("token present" if token_present else "no token")
        table.add_row(
            "Figma Source",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({figma_source}) — {'; '.join(bits)}[/{STYLE_MUTED}]",
        )
    else:
        escaped_reason = markup.escape(reason or "")
        table.add_row(
            "Figma Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Not configured ({figma_source}); {escaped_reason}[/{STYLE_MUTED}]",
        )


def add_teams_doctor_row(table: Table, teams_source: str, home=None) -> None:
    """Append Microsoft Teams Graph/token status. Never prints the token."""
    from pathlib import Path

    from collectors.teams import (
        reads_app_containers,
        resolve_teams_access_token,
        teams_history_candidates,
        teams_source_enabled,
    )
    from core.doctor_table_checks import sqlite_db_probe_ok

    args = argparse.Namespace(teams_source=teams_source)
    home = Path(home) if home is not None else Path.home()
    enabled, reason = teams_source_enabled(args, home=home)
    history_ok = any(
        sqlite_db_probe_ok(path, table_name="urls")
        for path in teams_history_candidates(home, app_containers=reads_app_containers(args))
    )
    token_present = bool(resolve_teams_access_token(args))
    if teams_source == "off":
        table.add_row(
            "Teams Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Disabled (off); enable with --teams-source auto[/{STYLE_MUTED}]",
        )
        return
    if enabled:
        if token_present:
            source_note = "Graph token present"
        elif history_ok:
            source_note = "local History readable"
        else:
            source_note = "History found but query failed"
        table.add_row(
            "Teams Source",
            OK_ICON if token_present or history_ok else WARN_ICON,
            f"[{STYLE_MUTED}]Enabled ({teams_source}) — {source_note} "
            f"(docs/runbooks/teams-source.md)[/{STYLE_MUTED}]",
        )
        return
    escaped_reason = markup.escape(reason or "no Graph token")
    table.add_row(
        "Teams Source",
        NA_ICON,
        f"[{STYLE_MUTED}]Not configured ({teams_source}); {escaped_reason}; "
        f"set TEAMS_ACCESS_TOKEN or use local Teams History "
        f"(docs/runbooks/teams-source.md)[/{STYLE_MUTED}]",
    )


def add_slack_doctor_row(table: Table, slack_source: str, *, home=None) -> None:
    """Append a Slack source status row. Never prints the token."""
    from pathlib import Path

    enabled, reason = slack_source_enabled(argparse.Namespace(slack_source=slack_source))
    token_present = bool(resolve_slack_token(argparse.Namespace()))
    desktop = detect_slack_desktop(Path(home) if home is not None else Path.home())
    desktop_note = "; Slack desktop found" if desktop is not None else ""
    if slack_source == "off":
        table.add_row(
            "Slack Source",
            NA_ICON,
            f"[{STYLE_MUTED}]Disabled ({slack_source}); enable with --slack-source on[/{STYLE_MUTED}]",
        )
        return
    if enabled:
        token_note = "token present" if token_present else "no token"
        table.add_row(
            "Slack Source",
            OK_ICON,
            f"[{STYLE_MUTED}]Enabled ({slack_source}) — {token_note}{desktop_note}[/{STYLE_MUTED}]",
        )
        return
    escaped_reason = markup.escape(reason or "")
    hint = "see docs/runbooks/slack-source.md"
    table.add_row(
        "Slack Source",
        NA_ICON,
        f"[{STYLE_MUTED}]Not configured ({slack_source}); {escaped_reason}; {hint}{desktop_note}[/{STYLE_MUTED}]",
    )


def add_remote_api_doctor_rows(
    table: Table,
    *,
    gh_mode: str,
    github_user: str | None,
    toggl_source: str,
    jira_sync: str,
    offline: bool = False,
    figma_source: str = "auto",
    teams_source: str = "auto",
    slack_source: str = "auto",
    home=None,
) -> None:
    """Append GitHub, Toggl, Figma, Teams, Slack, and Jira API integration rows."""
    add_gh_cli_doctor_row(table, offline=offline)
    add_github_doctor_row(table, gh_mode, github_user, offline=offline)
    add_toggl_doctor_row(table, toggl_source)
    add_figma_doctor_row(table, figma_source, home=home)
    add_teams_doctor_row(table, teams_source, home=home)
    add_slack_doctor_row(table, slack_source, home=home)
    # Sync readiness is about credentials, not the read-source toggle, so it is
    # evaluated in "auto" mode independently of --toggl-source.
    add_toggl_sync_doctor_row(table, "auto")
    add_jira_doctor_row(table, jira_sync)
