"""`gittan mcp` (the server an AI app starts) and `gittan mcp-setup` (connect it to one)."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.config import default_projects_config_option


@app.command("mcp")
def mcp(
    projects_config: Annotated[str, typer.Option(help="JSON config file")] = default_projects_config_option(),
) -> None:
    """Let an AI chat ask about your hours (MCP server; AI apps start it, see mcp-setup)."""
    from core.config import gittan_data_dir
    from core.mcp_protocol import serve_stdio
    from core.mcp_tools import build_server, default_config

    if sys.stdin.isatty():
        typer.echo(
            "This is a server for AI apps, which start it themselves. "
            "Run `gittan mcp-setup` to connect one. Ctrl-C stops it.",
            err=True,
        )
    serve_stdio(build_server(default_config(Path(projects_config).expanduser(), gittan_data_dir())))


@app.command("chat-start", hidden=True)
def chat_start(
    projects_config: Annotated[str, typer.Option(help="JSON config file")] = default_projects_config_option(),
) -> None:
    """Hook for Claude Code: ask which project a new chat is for, when Gittan cannot tell."""
    import os

    from core.chat_start import chat_start_note, hook_output
    from core.config import gittan_data_dir

    # A hook that fails shows an error in the person's chat. Better not to ask.
    try:
        event = json.loads(sys.stdin.read())
        note = chat_start_note(
            event, projects_config=Path(projects_config).expanduser(), data_dir=gittan_data_dir(), env=os.environ
        )
    except Exception:  # noqa: BLE001
        return
    if note:
        typer.echo(hook_output(note))


@app.command("mcp-setup")
def mcp_setup(
    app_name: Annotated[
        Optional[str], typer.Argument(metavar="[APP]", help="claude-desktop, claude-code or cursor. Leave out to see your choices.")
    ] = None,
    remove: Annotated[bool, typer.Option("--remove", help="Disconnect Gittan from the app again.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show what would be saved; change nothing.")] = False,
) -> None:
    """Connect Gittan to Claude Desktop, Claude Code or Cursor, so you can ask about your hours there."""
    from core import mcp_setup as setup

    try:
        entry = setup.server_entry(sys.argv[0])
    except setup.McpSetupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    apps = setup.json_apps(Path.home())
    snippet = json.dumps({"mcpServers": {setup.SERVER_NAME: entry}}, indent=2, ensure_ascii=False)
    if app_name is None:
        typer.echo("Connect Gittan to an AI app:\n")
        for key in (*apps, setup.CLAUDE_CODE):
            typer.echo(f"  gittan mcp-setup {key}")
        typer.echo(f"\nAnother app that speaks MCP: add this to its settings.\n\n{snippet}")
        typer.echo("\nThe app's AI sees the hours, projects and customer names it asks for. Nothing is approved without your answer.")
        return
    try:
        if app_name == setup.CLAUDE_CODE:
            command = ["claude", "mcp", "remove", "--scope", "user", setup.SERVER_NAME] if remove else setup.claude_code_command(entry)
            if dry_run:
                typer.echo(f"Would run: {shlex.join(command)}")
                return
            setup.run_claude(command)
            changed, label = True, "Claude Code"
        elif app_name in apps:
            target = apps[app_name]
            label = target.label
            if dry_run:
                typer.echo(f"Would {'remove gittan from' if remove else 'add to'} {target.config}:")
                if not remove:
                    typer.echo(snippet)
                return
            changed = setup.write_json_app(target, None if remove else entry)
        else:
            raise typer.BadParameter(f"{app_name!r} is not one of: {', '.join([*apps, setup.CLAUDE_CODE])}")
    except setup.McpSetupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if remove:
        typer.echo(f"Gittan is disconnected from {label}." if changed else f"Gittan was not connected to {label}.")
        return
    typer.echo(f"Gittan is connected to {label}." if changed else f"Gittan was already connected to {label}.")
    secrets = setup.secrets_not_copied()
    if secrets:
        typer.echo(
            f"Not copied to {label}, because it is secret: {', '.join(secrets)}. "
            "If GitHub work is missing there, save the key under Settings in the web view (`gittan serve`)."
        )
    typer.echo(f"Quit and reopen {label}, then ask: How many hours did I work last week, per customer?")
