"""SOURCE_ORDER-aligned doctor rows for local collector prerequisites."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.table import Table

from collectors.chrome import chrome_history_path
from collectors.conductor import _find_conductor_db
from collectors.lovable_cache import lovable_cache_status, lovable_desktop_has_cache_signals
from collectors.lovable_desktop import (
    lovable_desktop_has_storage_signals,
    lovable_desktop_history_candidates,
)
from collectors.zed import _find_zed_db
from core.cache_evidence_health import codec_missing_reason
from core.doctor_claude_retention_row import add_claude_retention_row
from core.doctor_copilot_cli_row import add_copilot_cli_doctor_row
from core.doctor_table_checks import (
    DoctorCheckStyle,
    access_required,
    doctor_check_db,
    doctor_probe_sqlite,
    sqlite_db_probe_ok,
)
from core.sources import CLOUD_AGENTS_SOURCE, GROK_BOT_SOURCE, LOVABLE_ACCOUNT_SOURCE
from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, WARN_ICON


@dataclass
class DoctorCollectorContext:
    """Inputs for registry-aligned collector doctor rows."""

    table: Table
    home: Path
    check_style: DoctorCheckStyle
    ok_icon: str = OK_ICON
    warn_icon: str = WARN_ICON
    fail_icon: str = FAIL_ICON
    na_icon: str = NA_ICON
    style_muted: str = "dim"


def _row(
    ctx: DoctorCollectorContext,
    label: str,
    icon: str,
    detail: str,
) -> None:
    ctx.table.add_row(label, icon, f"[{ctx.style_muted}]{detail}[/{ctx.style_muted}]")


def _row_readable_file(ctx: DoctorCollectorContext, label: str, path: Path) -> bool:
    if not path.exists():
        _row(ctx, label, ctx.na_icon, "Not installed")
        return False
    if not os.access(path, os.R_OK):
        _row(ctx, label, ctx.warn_icon, "No read access")
        return False
    _row(ctx, label, ctx.ok_icon, "Readable")
    return True


def _row_readable_dir(ctx: DoctorCollectorContext, label: str, path: Path, *, optional: bool = True) -> bool:
    if not path.exists():
        _row(ctx, label, ctx.na_icon if optional else ctx.fail_icon, "Not installed")
        return False
    if not os.access(path, os.R_OK):
        _row(ctx, label, ctx.warn_icon, "No read access")
        return False
    _row(ctx, label, ctx.ok_icon, "Readable")
    return True


def _row_logs_dir(ctx: DoctorCollectorContext, label: str, logs_path: Path) -> None:
    if not logs_path.exists():
        _row(ctx, label, ctx.na_icon, "Not installed")
    elif not os.access(logs_path, os.R_OK):
        _row(ctx, label, ctx.warn_icon, "No read access")
    else:
        _row(ctx, label, ctx.ok_icon, "Logs readable")


def _row_web_url_source(ctx: DoctorCollectorContext, label: str, chrome_ok: bool) -> None:
    if chrome_ok:
        _row(ctx, label, ctx.ok_icon, "Chrome History readable")
    else:
        _row(ctx, label, ctx.na_icon, "Requires Chrome History")


def _add_claude_desktop_row(ctx: DoctorCollectorContext) -> None:
    sessions_dir = (
        ctx.home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
    )
    if not sessions_dir.exists():
        _row(ctx, "Claude Desktop", ctx.na_icon, "Not installed")
        return
    try:
        has_sessions = any(sessions_dir.glob("**/*.jsonl"))
    except OSError:
        has_sessions = False
    if has_sessions and os.access(sessions_dir, os.R_OK):
        _row(ctx, "Claude Desktop", ctx.ok_icon, "Readable")
    elif os.access(sessions_dir, os.R_OK):
        _row(ctx, "Claude Desktop", ctx.warn_icon, "Installed; no session logs yet")
    else:
        _row(ctx, "Claude Desktop", ctx.warn_icon, "No read access")


def _add_claude_desktop_code_row(ctx: DoctorCollectorContext, codec_blocked: list[str]) -> None:
    from collectors.claude_desktop_events import claude_events_cache_status

    events_ok, events_reason = claude_events_cache_status(ctx.home)
    if codec_missing_reason(events_reason):
        codec_blocked.append("Claude Desktop (Code)")
    icon = ctx.ok_icon if events_ok else (ctx.fail_icon if codec_missing_reason(events_reason) else ctx.na_icon)
    _row(ctx, "Claude Desktop (Code)", icon, events_reason)


def _add_cursor_agent_row(ctx: DoctorCollectorContext) -> None:
    from collectors.cursor_agent_turns import cursor_structured_logs_dir
    from collectors.cursor_transcripts import transcript_files

    if chats := len(list(transcript_files(ctx.home))):
        _row(ctx, "Cursor (agent)", ctx.ok_icon, f"{chats} chats in Cursor and Grok Build on this computer")
        return
    logs_dir = cursor_structured_logs_dir(ctx.home)
    if not logs_dir.exists():
        _row(ctx, "Cursor (agent)", ctx.na_icon, "Not installed")
        return
    try:
        has_logs = any(logs_dir.glob("**/*.log"))
    except OSError:
        has_logs = False
    if has_logs and os.access(logs_dir, os.R_OK):
        _row(ctx, "Cursor (agent)", ctx.ok_icon, "Logs readable")
    elif os.access(logs_dir, os.R_OK):
        _row(ctx, "Cursor (agent)", ctx.warn_icon, "Installed; no structured logs yet")
    else:
        _row(ctx, "Cursor (agent)", ctx.warn_icon, "No read access")


def _add_codex_ide_row(ctx: DoctorCollectorContext) -> None:
    index_path = ctx.home / ".codex" / "session_index.jsonl"
    if not index_path.is_file():
        _row(ctx, "Codex IDE", ctx.na_icon, "Not installed")
        return
    if os.access(index_path, os.R_OK):
        _row(ctx, "Codex IDE", ctx.ok_icon, "Readable")
    else:
        _row(ctx, "Codex IDE", ctx.warn_icon, "No read access")


def _add_gemini_cli_row(ctx: DoctorCollectorContext) -> None:
    base_dir = ctx.home / ".gemini" / "tmp"
    if not base_dir.exists():
        _row(ctx, "Gemini CLI", ctx.na_icon, "Not installed")
        return
    try:
        has_chats = any(base_dir.glob("*/chats/session-*.json"))
    except OSError:
        has_chats = False
    if has_chats and os.access(base_dir, os.R_OK):
        _row(ctx, "Gemini CLI", ctx.ok_icon, "Readable")
    elif os.access(base_dir, os.R_OK):
        _row(ctx, "Gemini CLI", ctx.warn_icon, "Installed; no chat sessions yet")
    else:
        _row(ctx, "Gemini CLI", ctx.warn_icon, "No read access")


def _add_zed_row(ctx: DoctorCollectorContext) -> None:
    db_path = _find_zed_db(ctx.home)
    if db_path is None:
        _row(ctx, "Zed", ctx.na_icon, "Not installed")
        return
    doctor_probe_sqlite(ctx.table, db_path, "Zed", ctx.check_style)


def _add_conductor_row(ctx: DoctorCollectorContext) -> None:
    db_path = _find_conductor_db(ctx.home)
    if db_path is None:
        _row(ctx, "Conductor", ctx.na_icon, "Not installed")
        return
    doctor_probe_sqlite(ctx.table, db_path, "Conductor", ctx.check_style)


def _add_cloud_sessions_row(ctx: DoctorCollectorContext) -> None:
    from collectors.cloud_sessions import cloud_sessions_summary
    from core.config import gittan_data_dir

    data_dir = gittan_data_dir(None if ctx.home == Path.home() else ctx.home)
    summary = cloud_sessions_summary(data_dir)
    label = "Claude Code (cloud)"
    if not summary["present"]:
        _row(
            ctx,
            label,
            ctx.na_icon,
            "Not set up: phone/web sessions are synced by a scheduled cloud task "
            "(docs/runbooks/device-session-capture.md)",
        )
        return
    latest = summary["latest"]
    if latest is None:
        _row(ctx, label, ctx.warn_icon, f"No turns yet in {summary['path']}")
        return
    _row(
        ctx,
        label,
        ctx.ok_icon,
        f"{summary['turns']} turns synced, newest {latest.strftime('%Y-%m-%d %H:%M')} UTC",
    )


def _add_lovable_account_row(ctx: DoctorCollectorContext) -> None:
    from core.config import gittan_data_dir
    from core.lovable_account import EXPIRED, load_account
    from core.lovable_history import history_summary

    data_dir = gittan_data_dir(None if ctx.home == Path.home() else ctx.home)
    account = load_account(data_dir)
    if account.get("expired"):
        _row(ctx, LOVABLE_ACCOUNT_SOURCE, ctx.warn_icon, f"{EXPIRED} (gittan lovable connect)")
        return
    if not account.get("access_token"):
        _row(ctx, LOVABLE_ACCOUNT_SOURCE, ctx.na_icon, "Not connected (gittan lovable connect)")
        return
    summary = history_summary(data_dir)
    detail = f"Connected, {summary['prompts']} prompts in {summary['projects']} projects"
    if summary["not_counted"]:
        detail += f"; {summary['not_counted']} projects owned by others are not counted (gittan lovable projects)"
    _row(ctx, LOVABLE_ACCOUNT_SOURCE, ctx.ok_icon, detail)


def _add_grok_bot_row(ctx: DoctorCollectorContext) -> None:
    from collectors.grok_bot import grok_bot_enabled, load_history
    from core.config import gittan_data_dir

    data_dir = gittan_data_dir(None if ctx.home == Path.home() else ctx.home)
    enabled, reason = grok_bot_enabled(ctx.home, data_dir)
    if not enabled:
        _row(ctx, GROK_BOT_SOURCE, ctx.na_icon, str(reason))
        return
    bots, warning = load_history(data_dir)
    if warning:
        _row(ctx, GROK_BOT_SOURCE, ctx.warn_icon, warning)
        return
    kept = sum(len(bot["messages"]) for bot in bots.values())
    _row(ctx, GROK_BOT_SOURCE, ctx.ok_icon, f"{kept} of your messages to {len(bots)} bots kept; new ones with each report")


def _add_cloud_agents_row(ctx: DoctorCollectorContext) -> None:
    from core.cloud_agents import api_key, history_summary
    from core.config import gittan_data_dir

    data_dir = gittan_data_dir(None if ctx.home == Path.home() else ctx.home)
    summary = history_summary(data_dir)
    read = f"{summary['runs']} prompts to {summary['agents']} agents"
    if summary["automatic"]:
        read += f"; {summary['automatic']} automatic runs kept apart"
    if summary["unread"]:
        read += "; older ones are still being read (gittan cloud-agents sync)"
    if api_key(data_dir):
        _row(ctx, CLOUD_AGENTS_SOURCE, ctx.ok_icon, f"Key saved, {read}")
    else:
        detail = "No key saved (gittan cloud-agents connect)"
        _row(ctx, CLOUD_AGENTS_SOURCE, ctx.na_icon, f"{detail}; {read} kept" if summary["runs"] else detail)


def _add_figma_row(ctx: DoctorCollectorContext) -> None:
    from collectors.figma import detect_figma_settings

    path, status = detect_figma_settings(ctx.home)
    if path is not None:
        _row(ctx, "Figma", ctx.ok_icon, "Readable")
    elif status == "No read access":
        _row(ctx, "Figma", ctx.warn_icon, "No read access")
    else:
        _row(ctx, "Figma", ctx.na_icon, "Not installed")


def _add_lovable_row(ctx: DoctorCollectorContext, codec_blocked: list[str]) -> None:
    lh = lovable_desktop_history_candidates(ctx.home)
    if lh:
        doctor_check_db(ctx.table, lh[0], "Lovable (desktop)", "urls", ctx.check_style)
        return
    if lovable_desktop_has_storage_signals(ctx.home) or lovable_desktop_has_cache_signals(ctx.home):
        cache_ok, cache_reason = lovable_cache_status(ctx.home)
        if codec_missing_reason(cache_reason):
            codec_blocked.append("Lovable (desktop)")
        icon = (
            ctx.fail_icon
            if codec_missing_reason(cache_reason)
            else (ctx.ok_icon if cache_ok else ctx.na_icon)
        )
        _row(ctx, "Lovable (desktop)", icon, cache_reason)
    else:
        _row(ctx, "Lovable (desktop)", ctx.na_icon, "Not installed")


def _add_safari_row(ctx: DoctorCollectorContext) -> None:
    from collectors.safari import detect_safari_history, safari_history_path

    path, status = detect_safari_history(ctx.home)
    if status == "Safari history is only available on macOS":
        _row(ctx, "Safari", ctx.na_icon, status)
        return
    if status == "Full Disk Access required":
        _row(ctx, "Safari", ctx.fail_icon, "Full Disk Access required")
        return
    if path is None:
        # Missing DB: same probe wording as Chrome so doctor --json can tell
        # "not found" from a permission failure.
        doctor_check_db(ctx.table, safari_history_path(ctx.home), "Safari", "history_visits", ctx.check_style)
        return
    doctor_check_db(ctx.table, path, "Safari", "history_visits", ctx.check_style)


#: A month without a visit is worth saying: holidays are shorter, a broken log is not.
_TEAMS_QUIET_AFTER = timedelta(days=30)


def _add_teams_row(ctx: DoctorCollectorContext, *, app_containers: bool) -> None:
    from collectors.teams import (
        NEW_TEAMS_NEEDS_ON,
        detect_teams_install,
        newest_visit,
        teams_history_candidates,
    )

    installed, reason = detect_teams_install(ctx.home, app_containers=app_containers)
    history = teams_history_candidates(ctx.home, app_containers=app_containers)
    readable = [path for path in history if sqlite_db_probe_ok(path, table_name="urls")]
    if readable:
        # Teams can stop writing History while the file stays readable, so a green
        # row alone would hide that nothing has been logged for months.
        last = newest_visit(readable)
        if last is None:
            _row(ctx, "Microsoft Teams", ctx.na_icon, "History readable, but it holds no Teams visits")
        elif datetime.now(timezone.utc) - last > _TEAMS_QUIET_AFTER:
            _row(
                ctx,
                "Microsoft Teams",
                ctx.na_icon,
                f"Last visit in History: {last.astimezone():%Y-%m-%d}. "
                "If you have used Teams since, Gittan does not see it",
            )
        else:
            _row(ctx, "Microsoft Teams", ctx.ok_icon, f"History readable, last visit {last.astimezone():%Y-%m-%d}")
        return
    if history:
        _row(ctx, "Microsoft Teams", ctx.warn_icon, "History found but query failed")
        return
    if reason == "Full Disk Access required":
        _row(ctx, "Microsoft Teams", ctx.fail_icon, "Full Disk Access required")
        return
    if reason == NEW_TEAMS_NEEDS_ON:
        _row(ctx, "Microsoft Teams", ctx.na_icon, NEW_TEAMS_NEEDS_ON)
        return
    if installed:
        _row(
            ctx,
            "Microsoft Teams",
            ctx.warn_icon,
            "Installed; no readable History yet (docs/runbooks/teams-source.md)",
        )
        return
    _row(ctx, "Microsoft Teams", ctx.na_icon, "Not installed")


def _add_calendar_row(ctx: DoctorCollectorContext) -> None:
    from collectors.calendar import detect_calendar_db

    _cal_db, cal_status = detect_calendar_db(ctx.home)
    if _cal_db is not None:
        _row(ctx, "Calendar", ctx.ok_icon, "Readable (opt-in: --calendar-source on)")
    elif cal_status == "Full Disk Access required":
        _row(ctx, "Calendar", ctx.fail_icon, access_required())
    else:
        _row(ctx, "Calendar", ctx.na_icon, cal_status)


def _add_apple_mail_row(ctx: DoctorCollectorContext) -> None:
    mail_path = ctx.home / "Library" / "Mail"
    if not mail_path.exists():
        _row(ctx, "Apple Mail", ctx.na_icon, "Not installed")
        return
    try:
        list(mail_path.glob("V[0-9]*"))
        _row(ctx, "Apple Mail", ctx.ok_icon, "Readable")
    except PermissionError:
        _row(ctx, "Apple Mail", ctx.fail_icon, access_required())


def add_collector_doctor_rows(
    table: Table,
    home: Path,
    check_style: DoctorCheckStyle,
    *,
    codec_blocked: list[str],
    ok_icon: str = OK_ICON,
    warn_icon: str = WARN_ICON,
    fail_icon: str = FAIL_ICON,
    na_icon: str = NA_ICON,
    style_muted: str = "dim",
    teams_source: str = "auto",
) -> None:
    """Append collector rows grouped AI/IDE → passive → reference (SOURCE_ORDER)."""
    ctx = DoctorCollectorContext(
        table=table,
        home=home,
        check_style=check_style,
        ok_icon=ok_icon,
        warn_icon=warn_icon,
        fail_icon=fail_icon,
        na_icon=na_icon,
        style_muted=style_muted,
    )

    try:
        chrome_path = chrome_history_path(home)
    except PermissionError:  # the folder itself is closed to us; the probe below says so
        chrome_path = home / "Library" / "Application Support" / "Google" / "Chrome" / "Default" / "History"
    chrome_ok = sqlite_db_probe_ok(chrome_path, table_name="urls")

    # --- AI / IDE (SOURCE_ORDER) ---
    claude_projects = home / ".claude" / "projects"
    if claude_projects.exists() and os.access(claude_projects, os.R_OK):
        _row(ctx, "Claude Code CLI", ctx.ok_icon, "Readable")
        add_claude_retention_row(table, home, ok_icon=ok_icon, warn_icon=warn_icon, style_muted=style_muted)
    else:
        _row(ctx, "Claude Code CLI", ctx.na_icon, "Not installed")

    _add_claude_desktop_row(ctx)
    _add_claude_desktop_code_row(ctx, codec_blocked)
    _row_web_url_source(ctx, "Claude.ai (web)", chrome_ok)
    _row_web_url_source(ctx, "Gemini (web)", chrome_ok)

    cursor_log_path = (
        home / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "storage.json"
    )
    _row_readable_file(ctx, "Cursor", cursor_log_path)

    _add_cursor_agent_row(ctx)

    cursor_checkpoints = (
        home
        / "Library/Application Support/Cursor/User/globalStorage/anysphere.cursor-commits/checkpoints"
    )
    _row_readable_dir(ctx, "Cursor checkpoints", cursor_checkpoints)

    from collectors.antigravity import antigravity_base_dir
    from collectors.vscode import vscode_base_dirs
    from collectors.windsurf import windsurf_base_dirs

    _row_logs_dir(ctx, "Antigravity", antigravity_base_dir(home) / "logs")

    windsurf_logs = [base / "logs" for base in windsurf_base_dirs(home)]
    present = [p for p in windsurf_logs if p.exists()]
    if not present:
        _row(ctx, "Devin Desktop", ctx.na_icon, "Not installed")
    elif not any(os.access(p, os.R_OK) for p in present):
        _row(ctx, "Devin Desktop", ctx.warn_icon, "No read access")
    else:
        _row(ctx, "Devin Desktop", ctx.ok_icon, "Logs readable")

    vscode_logs = [base / "logs" for base in vscode_base_dirs(home)]
    vscode_present = [p for p in vscode_logs if p.exists()]
    if not vscode_present:
        _row(ctx, "VS Code", ctx.na_icon, "Not installed")
    elif not any(os.access(p, os.R_OK) for p in vscode_present):
        _row(ctx, "VS Code", ctx.warn_icon, "No read access")
    else:
        _row(ctx, "VS Code", ctx.ok_icon, "Logs readable")

    _add_codex_ide_row(ctx)

    add_copilot_cli_doctor_row(
        table,
        home,
        ok_icon=ok_icon,
        warn_icon=warn_icon,
        na_icon=na_icon,
        style_muted=style_muted,
    )

    _add_gemini_cli_row(ctx)
    _add_zed_row(ctx)
    _add_conductor_row(ctx)
    _add_cloud_sessions_row(ctx)
    _add_lovable_account_row(ctx)
    _add_cloud_agents_row(ctx)
    _add_grok_bot_row(ctx)

    # --- Passive context ---
    _add_apple_mail_row(ctx)
    _add_teams_row(ctx, app_containers=teams_source == "on")
    doctor_check_db(table, chrome_path, "Chrome", "urls", check_style)
    _add_safari_row(ctx)
    _row_web_url_source(ctx, "WordPress", chrome_ok)
    _row_web_url_source(ctx, "Lovable (web)", chrome_ok)
    _add_lovable_row(ctx, codec_blocked)
    _add_figma_row(ctx)

    # --- Opt-in scheduled ---
    _add_calendar_row(ctx)

    # --- Reference (coverage comparator) ---
    st_path = home / "Library" / "Application Support" / "Knowledge" / "knowledgeC.db"
    if not st_path.exists():
        st_path = home / "Library" / "Application Support" / "KnowledgeC" / "knowledgeC.db"
    if sys.platform == "darwin" or st_path.exists():
        doctor_check_db(table, st_path, "Screen Time", "ZOBJECT", check_style)
    else:
        _row(ctx, "Screen Time", ctx.na_icon, "Only on a Mac")
