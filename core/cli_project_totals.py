"""Typer command: project-totals — hours per project so far (confirmed vs detected max)."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from core.cli_app import app


@app.command("project-totals")
def project_totals_command(
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON for the web view.")] = False,
) -> None:
    """Total hours per project so far, from data already on disk (no collectors run).

    Confirmed = hours you confirmed (gittan reported). Detected max = the
    report's "Lifetime max" column: a ceiling over the window the local cache
    still covers, not time worked.
    """
    from core.project_totals import project_totals

    payload = project_totals()
    if as_json:
        typer.echo(json.dumps({"schema_version": "1", **payload}, ensure_ascii=False))
        return
    rows = payload["projects"]
    if not rows:
        typer.echo("No hours on disk yet. Run `gittan report` once to fill the cache.")
        return
    width = max(len(r["project"]) for r in rows)
    typer.echo(f"{'Project':<{width}}  {'Confirmed':>9}  {'Detected max':>12}")
    for r in rows:
        typer.echo(f"{r['project']:<{width}}  {r['confirmedHours']:>8.1f}h  {r['detectedMaxHours']:>11.1f}h")
    window = payload["detectedWindow"]
    if window:
        typer.echo(f"Detected max covers {window['from']} → {window['to']} and is a ceiling, not time worked.")
