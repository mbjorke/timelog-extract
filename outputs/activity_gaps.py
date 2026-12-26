"""Terminal section for time at the computer that no session covers."""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from core.activitywatch import ACTIVITYWATCH_SOURCE
from outputs.terminal_theme import (
    CLR_BERRY_BRIGHT,
    CLR_TEXT_SOFT,
    CLR_VALUE_ORANGE,
    STYLE_MUTED,
    WARN_ICON,
)

_MAX_ROWS = 15
_MAX_TITLE = 60


def _minutes(seconds: float) -> str:
    return f"{round(seconds / 60)}m"


def print_activity_gaps(console: Console, report: Any) -> None:
    """Print nothing unless the ActivityWatch source was turned on."""
    status = (getattr(report, "collector_status", None) or {}).get(ACTIVITYWATCH_SOURCE) or {}
    if not status.get("enabled"):
        return
    if status.get("reason"):
        console.print(Text.assemble(Text.from_markup(WARN_ICON), f" ActivityWatch: {status['reason']}"))
    gaps = report.activity_gaps
    if not gaps.available:
        return

    console.print()
    console.print("Outside every session", style=f"bold {CLR_BERRY_BRIGHT}")
    console.print(
        f"ActivityWatch saw {gaps.total_hours:.1f}h at the computer; "
        f"{gaps.uncovered_hours:.1f}h of it is in no session.",
        style=CLR_TEXT_SOFT,
    )
    # The longest blocks matter most, but they read best in the order they happened.
    longest = sorted(gaps.blocks, key=lambda b: -b.active_seconds)[:_MAX_ROWS]
    if longest:
        table = Table.grid(padding=(0, 2))
        table.add_column(style=CLR_TEXT_SOFT, no_wrap=True)
        table.add_column(style=CLR_VALUE_ORANGE, justify="right", no_wrap=True)
        table.add_column(style=STYLE_MUTED, overflow="fold")
        for block in sorted(longest, key=lambda b: b.start):
            what = ", ".join(f"{app} {_minutes(sec)}" for app, sec in block.apps) or "app not known"
            if block.titles:
                title = block.titles[0][0]
                if len(title) > _MAX_TITLE:
                    title = title[: _MAX_TITLE - 1] + "…"
                what += f" · {title}"
            table.add_row(
                f"{block.day} {block.start:%H:%M}-{block.end:%H:%M}",
                _minutes(block.active_seconds),
                Text(what),
            )
        console.print(table)
    hidden = len(gaps.blocks) - len(longest)
    more = f"{hidden} shorter not shown. " if hidden else ""
    console.print(
        f"{more}For you to look through: not in the hours above and not billable.",
        style=STYLE_MUTED,
    )
