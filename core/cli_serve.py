"""`gittan serve`: the local bridge the Gittan web view talks to.

See ``core/local_bridge.py`` for the routes and guards. The web view may be
served from anywhere; the data stays on this machine.
"""

from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Annotated, Optional

import typer

import core.cli_hive  # noqa: F401  (registers `gittan hive-install`)
from core.cli_app import app
from core.config import default_projects_config_option
from core.local_bridge import BridgeConfig, make_server, normalise_origin
from core.serve_ui import default_ui_dir, serve_until_stopped, take_over, ui_ready

DEFAULT_PORT = 8787


def should_open_browser(flag: Optional[bool], interactive: bool, env) -> bool:
    """--open/--no-open win; otherwise open when run in a terminal, unless GITTAN_SERVE_NO_OPEN is set."""
    if flag is not None:
        return flag
    return interactive and not env.get("GITTAN_SERVE_NO_OPEN")


def _open_when_built(installer, url: str) -> None:
    installer.wait()
    webbrowser.open(url)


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
    hive_src: Annotated[
        Optional[str],
        typer.Option("--hive-src", help="Your gittan-hive (briox-buddy) clone. Used to build the web view when none is installed; remembered."),
    ] = None,
    open_browser: Annotated[
        Optional[bool],
        typer.Option("--open/--no-open", help="Open the web view in your browser. Default: yes when run in a terminal."),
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
    from core.config import gittan_data_dir
    from core.serve_token import load_or_create_token, url_with_token, write_launcher

    try:
        token = load_or_create_token(gittan_data_dir())
    except OSError as exc:
        typer.echo(f"Could not create the serve token in ~/.gittan: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    config = BridgeConfig(
        port=port,
        projects_config=Path(os.path.abspath(Path(projects_config).expanduser())),
        allowed_origins=origins,
        ui_dir=ui_dir,  # checked per request, so installing the web view later needs no restart
        token=token,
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
    url = f"http://127.0.0.1:{config.port}"
    # Pages need the token; the link carries it in the fragment, which never reaches a server.
    open_url = url_with_token(url, token)
    if not ui and not ui_ready(config.ui_dir):
        from core.hive_install import auto_install

        typer.echo(auto_install(config.ui_dir, explicit_source=Path(hive_src).expanduser() if hive_src else None))
        typer.echo(f"Open {open_url} in your browser (this machine only).")
    elif ui_ready(config.ui_dir):
        if not ui:
            from core.hive_install import refresh_if_stale

            # A pulled clone must show up without a manual rebuild.
            updating = refresh_if_stale(config.ui_dir, explicit_source=Path(hive_src).expanduser() if hive_src else None)
            if updating:
                typer.echo(updating)
        typer.echo(f"Gittan is running. Open {open_url} in your browser (this machine only).")
    else:
        typer.echo(f"Gittan bridge on {url} (this machine only).")
    typer.echo("Web pages allowed: this machine" + (", " + ", ".join(sorted(origins)) if origins else "") + ".")
    for origin in sorted(origins):
        typer.echo(f"Connect {origin} once with: {url_with_token(origin, token)}")
    typer.echo("Ctrl-C to stop.")
    if should_open_browser(open_browser, sys.stdout.isatty(), os.environ):
        # The browser launcher's arguments are readable by other accounts: hand it a
        # private file that forwards to the token link, never the link itself.
        try:
            launch_url = write_launcher(gittan_data_dir(), open_url).as_uri() if token else url
        except OSError:
            launch_url = url  # the tab then asks for the link printed above
        # After the server is listening, so the first request finds it.
        from core.hive_install import INSTALLER as _installer

        if ui_ready(config.ui_dir) and _installer.state == "installing":
            # Open on the new build, not the old one it replaces (gives up after the build timeout).
            threading.Thread(target=_open_when_built, args=(_installer, launch_url), daemon=True).start()
        else:
            threading.Timer(0.5, webbrowser.open, args=(launch_url,)).start()
    from core.local_bridge import prewarm_report

    prewarm_report(config)  # the hours are ready (or the last ones on disk) when the browser asks
    try:
        serve_until_stopped(server, config.lock)
    finally:
        from core.hive_install import INSTALLER

        INSTALLER.stop()  # a newer gittan serve builds it again; two builds in one clone would collide
