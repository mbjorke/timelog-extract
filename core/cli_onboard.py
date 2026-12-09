"""`gittan onboard`: first-run setup for apps, without prompts.

``gittan onboard --json`` says what is set up (projects config, customers,
whether any project is billable yet) and lists local GitHub clones that could
become a project. With ``--customer`` it creates the first customer and the
project that bills to it. ``gittan setup`` stays the terminal wizard; this is
the same first step for the Gittan web view (via ``gittan serve``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.config import default_projects_config_option
from core.onboarding import (
    FirstCustomer,
    OnboardingError,
    apply_first_customer,
    discover_local_repos,
    onboarding_status,
)


def _rate(raw: Optional[str]) -> Optional[float]:
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip().replace(",", "."))
    except ValueError as exc:
        raise typer.BadParameter("--hourly-rate must be a number of euros") from exc


@app.command("onboard")
def onboard(
    customer: Annotated[Optional[str], typer.Option(help="First customer's name. Creates it (and the project) when given.")] = None,
    project: Annotated[Optional[str], typer.Option(help="Project that bills to the customer. Default: the customer's name.")] = None,
    hourly_rate: Annotated[Optional[str], typer.Option("--hourly-rate", help="Customer's hourly rate in EUR.")] = None,
    repo: Annotated[Optional[list[str]], typer.Option("--repo", help="GitHub repo (owner/name) whose work belongs to the project. Repeatable.")] = None,
    term: Annotated[Optional[list[str]], typer.Option("--term", help="Word that marks the project's work (calendar, window title…). Repeatable.")] = None,
    no_repos: Annotated[bool, typer.Option("--no-repos", help="Status only: skip looking for local git clones.")] = False,
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
    dry_run: Annotated[bool, typer.Option(help="Show the result; write nothing.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON (for apps).")] = False,
):
    """First customer and project without prompts; without --customer, show what is set up."""
    path = Path(config).expanduser()
    if customer is None:
        if project or hourly_rate or repo or term:
            raise typer.BadParameter("--project, --hourly-rate, --repo and --term need --customer")
        status = onboarding_status(path, repos=None if no_repos else discover_local_repos)
        if as_json:
            typer.echo(json.dumps(status, ensure_ascii=False))
            return
        typer.echo(f"Projects config: {status['config_path']}" + ("" if status["config_exists"] else " (not created yet)"))
        typer.echo(f"Projects: {len(status['projects'])} · customers: {len(status['customers'])} · billable: {'yes' if status['ready'] else 'no'}")
        for problem in status["problems"]:
            typer.echo(f"Problem: {problem}")
        free = [r for r in status["repos"] if not r["linked_to"]]
        if free:
            typer.echo("Local repos not in a project yet: " + ", ".join(r["slug"] for r in free[:10]))
        if not status["ready"] and not status["problems"]:
            typer.echo('Next: gittan onboard --customer "Name" --hourly-rate 95 --repo owner/name')
        return
    request = FirstCustomer(
        customer=customer,
        project=project or "",
        hourly_rate_eur=_rate(hourly_rate),
        repos=list(repo or []),
        terms=list(term or []),
    )
    try:
        result = apply_first_customer(request, path, dry_run=dry_run)
    except OnboardingError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False))
        return
    verb = "Would save" if dry_run else ("Saved" if result["changed"] else "No change")
    rate = result["customer"]["hourly_rate_eur"]
    typer.echo(
        f"{verb}: {result['project']['name']} → {result['customer']['display_name']}"
        + (f" · {rate:.2f} €/h" if rate else " · no hourly rate yet")
    )
    typer.echo(f"  words: {', '.join(result['project']['match_terms'])}")
