"""Typer commands: count the work in Cursor and Grok Build cloud agents."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from core.cli_app import app
from outputs.terminal_theme import CLR_VALUE_ORANGE, FAIL_ICON, OK_ICON, STYLE_MUTED

cloud_agents_app = typer.Typer(help="Count work in your Cursor and Grok cloud agents.", no_args_is_help=True)
app.add_typer(cloud_agents_app, name="cloud-agents")


def _fail(console: Console, message: str, next_step: str) -> typer.Exit:
    console.print(f"{FAIL_ICON} [{CLR_VALUE_ORANGE}]{escape(message)}[/{CLR_VALUE_ORANGE}]")
    console.print(f"[{STYLE_MUTED}]Next: {escape(next_step)}[/{STYLE_MUTED}]")
    return typer.Exit(code=1)


def _sync(console: Console, days: int) -> None:
    from core.cloud_agents import CloudAgentsError, history_summary, sync_history
    from core.config import gittan_data_dir
    from core.integration_keys import StoreError

    data_dir = gittan_data_dir()
    try:
        with console.status("Reading your cloud agents..."):
            sync_history(data_dir, datetime.now(timezone.utc) - timedelta(days=days), force=True)
    except (CloudAgentsError, StoreError, OSError) as exc:
        raise _fail(console, str(exc), "gittan cloud-agents sync") from exc
    summary = history_summary(data_dir)
    console.print(
        f"{OK_ICON} [{CLR_VALUE_ORANGE}]{summary['runs']}[/{CLR_VALUE_ORANGE}] prompts "
        f"to [{CLR_VALUE_ORANGE}]{summary['agents']}[/{CLR_VALUE_ORANGE}] cloud agents."
    )
    if summary["automatic"]:
        console.print(
            f"[{STYLE_MUTED}]{summary['automatic']} more were started by a program, seconds after one another. "
            f"They are not in your hours; the web view lists them per project.[/{STYLE_MUTED}]"
        )


@cloud_agents_app.command("connect")
def connect(
    days: Annotated[int, typer.Option(min=1, help="How many days back to read now.")] = 90,
):
    """Save your API key (one key covers Cursor and Grok Build) and read your cloud agents."""
    from core.cloud_agents import KEY_PAGE, SERVICE, CloudAgentsClient, CloudAgentsError
    from core.integration_keys import TOKEN_ERROR, TOKEN_RE, StoreError, save, store_path

    console = Console()
    console.print(f"Create a user API key at {KEY_PAGE} and paste it here. It is not shown.")
    key = typer.prompt("API key", hide_input=True).strip()
    path = store_path()
    if path is None:
        raise _fail(console, "Gittan's data folder could not be found.", "gittan doctor")
    if not TOKEN_RE.fullmatch(key):
        raise _fail(console, TOKEN_ERROR, "gittan cloud-agents connect")
    try:
        CloudAgentsClient(key).get("/v1/agents", limit=1)
        save(path, SERVICE, {"api_token": key})
    except (CloudAgentsError, StoreError, OSError) as exc:
        raise _fail(console, str(exc), "gittan cloud-agents connect") from exc
    _sync(console, days)
    console.print(f"[{STYLE_MUTED}]Next: gittan report --last-week[/{STYLE_MUTED}]")


@cloud_agents_app.command("sync")
def sync(
    days: Annotated[int, typer.Option(min=1, help="How many days back to read.")] = 90,
):
    """Read new cloud agent work now, and further back than before if asked."""
    from core.cloud_agents import api_key

    console = Console()
    if not api_key():
        raise _fail(console, "No Cursor/Grok key is saved.", "gittan cloud-agents connect")
    _sync(console, days)


@cloud_agents_app.command("disconnect")
def disconnect():
    """Forget the key on this computer. Hours already read stay."""
    from core.cloud_agents import SERVICE
    from core.integration_keys import StoreError, clear, store_path

    console = Console()
    path = store_path()
    try:
        if path is not None:
            clear(path, SERVICE)
    except (StoreError, OSError) as exc:
        raise _fail(console, str(exc), "gittan doctor") from exc
    console.print(f"{OK_ICON} The Cursor/Grok key is removed. Revoke it at the service too if you no longer use it.")
