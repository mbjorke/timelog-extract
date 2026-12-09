"""`gittan hive-install`: download the prebuilt Gittan web view into ~/.gittan/hive.

`gittan serve` does this by itself on first run; this command is for updating,
pinning a version, or installing ahead of time. See ``core/hive_release.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.hive_install import install_lock
from core.hive_release import (
    HiveReleaseError,
    install_release,
    installed_version,
    manifest_location,
)
from core.serve_ui import default_ui_dir


@app.command("hive-install")
def hive_install(
    version: Annotated[Optional[str], typer.Option("--version", help="A web view version, e.g. 0.1.0. Default: the newest.")] = None,
    manifest: Annotated[
        Optional[str],
        typer.Option("--manifest", help="A gittan-hive.json release manifest (URL or file) instead of the published releases."),
    ] = None,
    ui: Annotated[Optional[str], typer.Option("--ui", help="Install here instead of ~/.gittan/hive.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON (for apps).")] = False,
):
    """Download the Gittan web view, check its sha256 and install it for gittan serve."""
    ui_dir = Path(ui).expanduser() if ui else default_ui_dir()
    before = installed_version(ui_dir)
    try:
        location = manifest_location(ui_dir.parent, version=version, explicit=manifest)
        if not as_json:
            typer.echo(f"Downloading the Gittan web view from {location} …")
        with install_lock(ui_dir.parent, timeout=60):  # the same lock gittan serve's install holds
            got = install_release(ui_dir, location=location, expect_version=version)
    except (HiveReleaseError, TimeoutError, OSError) as exc:
        if as_json:
            typer.echo(json.dumps({"ok": False, "error": str(exc), "installed": before}))
        else:
            typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    if as_json:
        typer.echo(json.dumps({"ok": True, "version": got.version, "previous": before, "path": str(ui_dir)}))
        return
    was = f" (was {before})" if before and before != got.version else ""
    typer.echo(f"Installed web view {got.version}{was} in {ui_dir}, sha256 checked.")
    typer.echo("Start (or restart) gittan serve and open http://127.0.0.1:8787")
