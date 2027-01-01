"""Doctor table row for evidence shadow-log durability state (GH-274)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from rich.table import Table


def add_shadow_log_row(
    table: Table,
    config_path: Path,
    *,
    ok_icon: str,
    na_icon: str,
    style_muted: str,
    home: Optional[Path] = None,
) -> None:
    """Surface whether observed evidence is being captured durably.

    It is on by default, because source logs (Cursor/Claude histories, browser
    data) rotate and old evidence would silently decay (GH-274). Off means the
    person chose it, or there is no config yet: neutral, never a warning.
    """
    from core.evidence_store import shadow_log_config_setting, store_health

    if shadow_log_config_setting(config_path) == "on":
        health = store_health(home=home)
        detail = (
            f"Shadow log: on (config) — {health.get('total_records', 0)} records, "
            f"last capture {health.get('last_captured_at') or 'never'}"
        )
        if health.get("enabled") and not health.get("chain_ok", True):
            detail += " — chain integrity FAILED (run `gittan evidence`)"
        table.add_row("Evidence store", ok_icon, f"[{style_muted}]{detail}[/{style_muted}]")
        return
    table.add_row(
        "Evidence store",
        na_icon,
        f"[{style_muted}]Shadow log: off — observed evidence decays as source logs rotate. "
        f'It is kept once there is a timelog_projects.json without "shadow_log": "off" '
        f"(or per run: --shadow-log on).[/{style_muted}]",
    )
