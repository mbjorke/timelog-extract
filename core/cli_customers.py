"""Prompt-free customer edits: `gittan customers-show` and `gittan customers-set`.

For apps that drive Gittan (the Gittan web view's customer dialog). Customer
files live in ``<gittan data dir>/invoice/customers/<slug>.yaml``; see
``core/customer_files.py`` for what is read and how edits keep the rest of a file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.config import as_list, default_projects_config_option, load_projects_config_payload
from core.customer_files import (
    SLUG_RE,
    Customer,
    CustomerChange,
    CustomerFileError,
    apply_change,
    customers_dir,
    load_customers,
    parse_customer,
    read_customer_text,
    write_customer,
)


def _projects_by_customer(config: str) -> dict[str, list[str]]:
    """Project names per project `customer` value, so a customer shows what bills to it."""
    try:
        payload = load_projects_config_payload(Path(config).expanduser())
    except (OSError, ValueError):
        return {}
    out: dict[str, list[str]] = {}
    for profile in payload.get("projects", []):
        if not isinstance(profile, dict) or not str(profile.get("name", "")).strip():
            continue
        key = str(profile.get("customer", "")).strip() or str(profile.get("name", "")).strip()
        out.setdefault(key, []).append(str(profile["name"]).strip())
    return out


def _view(customer: Customer, projects: dict[str, list[str]]) -> dict:
    data = customer.as_dict()
    data["projects"] = sorted({p for key in customer.customer_keys for p in projects.get(key, [])})
    data["invoiced_periods"] = len(customer.invoiced_periods)
    return data


def _rate(raw: Optional[str]) -> Optional[float | str]:
    if raw is None:
        return None
    text = raw.strip().replace(",", ".")
    if text in ("", "none"):
        return ""
    try:
        value = float(text)
    except ValueError as exc:
        raise typer.BadParameter("--hourly-rate must be a number of euros, or 'none'") from exc
    if not (0 < value < 100_000) or round(value, 2) != value:
        raise typer.BadParameter("--hourly-rate must be above 0, below 100000, with at most 2 decimals")
    return value


@app.command("customers-show")
def customers_show(
    projects_config: Annotated[str, typer.Option(help="Projects config, to list each customer's projects.")] = default_projects_config_option(),
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON (for apps).")] = False,
):
    """List customers: name, hourly rate, customer keys and the projects that bill to them."""
    customers, problems = load_customers()
    projects = _projects_by_customer(projects_config)
    views = [_view(c, projects) for c in customers]
    if as_json:
        typer.echo(json.dumps({"schema_version": "1", "customers": views, "problems": problems}, ensure_ascii=False))
        return
    if not views and not problems:
        typer.echo(f"No customer files in {customers_dir()}. Add one with `gittan customers-set SLUG --name ...`.")
    for v in views:
        rate = f"{v['hourly_rate_eur']:.2f} €/h" if v["hourly_rate_eur"] is not None else (v["billing_model"] or "no rate")
        typer.echo(f"{v['slug']}: {v['display_name'] or '(no name)'} · {rate}")
        typer.echo(f"  keys: {', '.join(v['customer_keys']) or '(none)'} · projects: {', '.join(v['projects']) or '(none)'}")
    for problem in problems:
        typer.echo(f"Could not read {problem}", err=True)


@app.command("customers-set")
def customers_set(
    slug: Annotated[str, typer.Argument(help="Customer file name without .yaml, e.g. kettu.")],
    name: Annotated[Optional[str], typer.Option("--name", help="Display name on invoices.")] = None,
    hourly_rate: Annotated[Optional[str], typer.Option("--hourly-rate", help="EUR per hour, or 'none' to remove.")] = None,
    billing_model: Annotated[Optional[str], typer.Option(help="e.g. hourly, retainer.")] = None,
    add_key: Annotated[Optional[list[str]], typer.Option("--add-key", help="Project `customer` value that bills to this customer. Repeatable.")] = None,
    remove_key: Annotated[Optional[list[str]], typer.Option("--remove-key", help="Customer key to remove. Repeatable.")] = None,
    create: Annotated[bool, typer.Option(help="Create the file if it does not exist.")] = False,
    projects_config: Annotated[str, typer.Option(help="Projects config, to list the customer's projects.")] = default_projects_config_option(),
    dry_run: Annotated[bool, typer.Option(help="Show the result; write nothing.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the customer as JSON.")] = False,
):
    """Edit one customer file without prompts. Only the fields you pass change."""
    if not SLUG_RE.fullmatch(slug):
        raise typer.BadParameter("slug must be lower-case letters, digits and '-', at most 64 characters")
    change = CustomerChange(
        display_name=name,
        billing_model=billing_model,
        hourly_rate_eur=_rate(hourly_rate),
        add_keys=[" ".join(k.split()) for k in as_list(add_key or []) if k.strip()],
        remove_keys=[" ".join(k.split()) for k in as_list(remove_key or []) if k.strip()],
    )
    if change.empty():
        raise typer.BadParameter("nothing to change: pass --name, --hourly-rate, --billing-model, --add-key or --remove-key")

    path = customers_dir() / f"{slug}.yaml"
    if path.is_file():
        before = read_customer_text(path)
    elif create:
        if not name:
            raise typer.BadParameter("a new customer needs --name")
        before = ""
        if not change.add_keys:
            change.add_keys = [" ".join(name.split())]
    else:
        typer.echo(f"No customer file {path}. Pass --create to make one.", err=True)
        raise typer.Exit(code=2)

    try:
        after = apply_change(before, change)
        customer = parse_customer(slug, after)
    except CustomerFileError as exc:
        typer.echo(f"{path.name}: {exc}. Nothing was changed.", err=True)
        raise typer.Exit(code=1) from exc

    changed = after != before
    if changed and not dry_run:
        write_customer(path, after)

    view = _view(customer, _projects_by_customer(projects_config))
    if as_json:
        typer.echo(json.dumps({"changed": changed, "dry_run": dry_run, "created": not before, "customer": view}, ensure_ascii=False))
        return
    verb = "Would save" if dry_run else ("Saved" if changed else "No change")
    rate = f"{view['hourly_rate_eur']:.2f} €/h" if view["hourly_rate_eur"] is not None else "no rate"
    typer.echo(f"{verb}: {slug} · {view['display_name']} · {rate} · keys: {', '.join(view['customer_keys'])}")
