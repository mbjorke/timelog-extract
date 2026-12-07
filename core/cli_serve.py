"""`gittan serve`: the local bridge the Gittan web view talks to.

See ``core/local_bridge.py`` for the routes and guards. The web view may be
served from anywhere; the data stays on this machine.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.config import default_projects_config_option
from core.local_bridge import BridgeConfig, make_server, normalise_origin
from core.serve_ui import default_ui_dir, install_graceful_stop, take_over, ui_ready

DEFAULT_PORT = 8787


@app.command("serve")
def serve(
    port: Annotated[int, typer.Option(help="Port on 127.0.0.1.")] = DEFAULT_PORT,
    allow_origin: Annotated[
        Optional[list[str]],
        typer.Option(
            "--allow-origin",
            help="A web origin (https://host[:port]) that may call the bridge, besides pages on this machine. Repeatable. Also GITTAN_SERVE_ORIGINS (comma-separated).",
        ),
    ] = None,
    projects_config: Annotated[str, typer.Option(help="Projects config, for billing's project-to-customer map.")] = default_projects_config_option(),
    ui: Annotated[
        Optional[str],
        typer.Option("--ui", help="A built Gittan web view (folder with index.html) to serve at /. Default: ~/.gittan/hive."),
    ] = None,
):
    """Serve ~/.gittan to the Gittan web view on 127.0.0.1 only. Ctrl-C stops it."""
    if not 0 < port < 65536:
        raise typer.BadParameter("--port must be 1-65535")
    raw = list(allow_origin or []) + [o for o in os.environ.get("GITTAN_SERVE_ORIGINS", "").split(",") if o.strip()]
    try:
        origins = frozenset(normalise_origin(o) for o in raw)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    ui_dir = Path(ui).expanduser() if ui else default_ui_dir()
    if ui and not ui_ready(ui_dir):
        raise typer.BadParameter(f"--ui: no index.html in {ui_dir}")
    config = BridgeConfig(
        port=port,
        projects_config=Path(projects_config).expanduser(),
        allowed_origins=origins,
        ui_dir=ui_dir,  # checked per request, so installing the web view later needs no restart
    )
    try:
        server = make_server(config)
    except OSError:
        # Most often an earlier gittan serve (another terminal, an older version): replace it.
        stopped, message = take_over(port, say=typer.echo)
        typer.echo(message, err=not stopped)
        if not stopped:
            raise typer.Exit(code=0 if "already running" in message else 1)
        try:
            server = make_server(config)
        except OSError as exc:
            typer.echo(f"Could not listen on 127.0.0.1:{port}: {exc}", err=True)
            raise typer.Exit(code=1) from exc
    install_graceful_stop(server, config.lock)
    url = f"http://127.0.0.1:{config.port}"
    if ui_ready(config.ui_dir):
        typer.echo(f"Gittan is running. Open {url} in your browser (this machine only).")
    else:
        typer.echo(f"Gittan bridge on {url} (this machine only).")
    typer.echo("Web pages allowed: this machine" + (", " + ", ".join(sorted(origins)) if origins else "") + ".")
    typer.echo("Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
