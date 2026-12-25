"""Typer commands: connect a Lovable account, so work in Lovable reaches the report."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from core.cli_app import app
from outputs.terminal_theme import (
    CLR_VALUE_ORANGE,
    FAIL_ICON,
    OK_ICON,
    STYLE_BORDER,
    STYLE_LABEL,
    STYLE_MUTED,
)

lovable_app = typer.Typer(help="Count work in your Lovable projects.", no_args_is_help=True)
app.add_typer(lovable_app, name="lovable")


def _fail(console: Console, message: str, next_step: str) -> typer.Exit:
    console.print(f"{FAIL_ICON} [{CLR_VALUE_ORANGE}]{escape(message)}[/{CLR_VALUE_ORANGE}]")
    console.print(f"[{STYLE_MUTED}]Next: {escape(next_step)}[/{STYLE_MUTED}]")
    return typer.Exit(code=1)


def _sync(console: Console, days: int) -> None:
    from core.config import gittan_data_dir
    from core.lovable_account import LovableAuthError
    from core.lovable_history import history_summary, sync_history
    from core.mcp_http_client import McpError

    data_dir = gittan_data_dir()
    try:
        with console.status("Reading your Lovable projects..."):
            sync_history(data_dir, datetime.now(timezone.utc) - timedelta(days=days), force=True)
    except LovableAuthError as exc:
        raise _fail(console, str(exc), "gittan lovable connect") from exc
    except (McpError, OSError, ValueError) as exc:
        raise _fail(console, f"Lovable did not answer ({exc}).", "Run `gittan lovable sync` again in a moment.") from exc
    summary = history_summary(data_dir)
    console.print(
        f"{OK_ICON} [{CLR_VALUE_ORANGE}]{summary['prompts']}[/{CLR_VALUE_ORANGE}] prompts "
        f"in [{CLR_VALUE_ORANGE}]{summary['projects']}[/{CLR_VALUE_ORANGE}] projects."
    )
    if summary["not_counted"]:
        console.print(
            f"[{STYLE_MUTED}]{summary['not_counted']} projects belong to someone else and are not counted, because "
            f"Lovable does not say who wrote a prompt. See them with `gittan lovable projects`.[/{STYLE_MUTED}]"
        )


@lovable_app.command("connect")
def connect(
    days: Annotated[int, typer.Option(min=1, help="How many days back to read now.")] = 90,
):
    """Sign in to Lovable in the browser (read-only) and read your projects."""
    import webbrowser

    from core.lovable_account import LovableAuthError, SignIn
    from core.mcp_http_client import McpError

    console = Console()
    try:
        sign_in = SignIn()
        console.print("Opening Lovable in your browser. If nothing opens, use this address:")
        console.print(sign_in.url, soft_wrap=True, markup=False, highlight=False)
        webbrowser.open(sign_in.url)
        account = sign_in.finish()
    except (LovableAuthError, McpError) as exc:
        raise _fail(console, str(exc), "gittan lovable connect") from exc
    console.print(f"{OK_ICON} Connected as [{STYLE_LABEL}]{escape(account['name'] or 'you')}[/{STYLE_LABEL}].")
    _sync(console, days)
    console.print(f"[{STYLE_MUTED}]Next: gittan report --last-week[/{STYLE_MUTED}]")


@lovable_app.command("sync")
def sync(
    days: Annotated[int, typer.Option(min=1, help="How many days back to read.")] = 90,
):
    """Read new Lovable work now, and further back than before if asked."""
    _sync(Console(), days)


@lovable_app.command("projects")
def projects():
    """List your Lovable projects and which of them count."""
    from core.bridge_lovable import project_rows

    console = Console()
    rows = project_rows(None)
    if not rows:
        raise _fail(console, "No Lovable projects read yet.", "gittan lovable connect")
    table = Table(border_style=STYLE_BORDER)
    for column in ("Project", "Workspace", "Counts", "Prompts", "Id"):
        table.add_column(column)
    for row in rows:
        table.add_row(
            escape(row["name"]), escape(row["workspace"]), "yes" if row["counts"] else "no", str(row["prompts"]), row["id"]
        )
    console.print(table)


def _set_counts(project: str, counts: bool) -> None:
    from core.bridge_lovable import project_rows
    from core.integration_keys import StoreError
    from core.lovable_history import set_project_counts

    console = Console()
    wanted = project.strip().casefold()
    found = [row for row in project_rows(None) if wanted in (row["id"], row["name"].casefold())]
    if len(found) != 1:
        problem = "More than one project has that name." if found else "No Lovable project with that name or id."
        raise _fail(console, problem, "gittan lovable projects, then use the id.")
    try:
        set_project_counts(found[0]["id"], counts)
    except (StoreError, OSError) as exc:
        raise _fail(console, str(exc), "gittan lovable connect") from exc
    console.print(f"{OK_ICON} {escape(found[0]['name'])} {'counts' if counts else 'does not count'} from now on.")
    if counts:
        _sync(console, 90)


@lovable_app.command("include")
def include(project: Annotated[str, typer.Argument(help="Project name or id.")]):
    """Count a project someone else owns, when you are the one who prompts in it."""
    _set_counts(project, True)


@lovable_app.command("exclude")
def exclude(project: Annotated[str, typer.Argument(help="Project name or id.")]):
    """Stop counting a project."""
    _set_counts(project, False)


@lovable_app.command("disconnect")
def disconnect():
    """Forget the Lovable sign-in on this computer. Hours already read stay."""
    from core.lovable_account import disconnect as forget

    console = Console()
    if forget():
        console.print(f"{OK_ICON} Lovable is disconnected.")
    else:
        console.print("Lovable was not connected.")
