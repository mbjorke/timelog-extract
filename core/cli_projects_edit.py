"""Prompt-free project rule edits: `gittan projects-show` and `gittan projects-set`.

For apps that drive Gittan (the Gittan web view's "Redigera" dialog), where the
interactive `gittan projects` / `gittan map` menus cannot run. Edits touch only
the fields named on the command line; every other key in the profile, known or
not, is left exactly as it was. A timestamped backup is written before each save.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.config import (
    as_list,
    backup_projects_config_if_exists,
    default_projects_config_option,
    load_projects_config_payload,
    normalize_profile,
    save_projects_config_payload,
)

_MAX_TERM = 200


def _str_list(value) -> list[str]:
    """Stored list or comma-separated string (both are valid config), as a list."""
    return as_list(value)


def _norm(value) -> str:
    """Compare names and terms the way matching does: collapsed spaces, any case."""
    return " ".join(str(value).split()).lower()


def _project_view(raw: dict) -> dict:
    return {
        "name": str(raw.get("name", "")).strip(),
        "customer": str(raw.get("customer", "")).strip() or str(raw.get("name", "")).strip(),
        "enabled": bool(raw.get("enabled", True)),
        "match_terms": _str_list(raw.get("match_terms")),
        "tracked_urls": _str_list(raw.get("tracked_urls")),
        "nocfo_contact_id": raw.get("nocfo_contact_id"),
        "nocfo_product_id": raw.get("nocfo_product_id"),
    }


def _load(config: str) -> tuple[Path, dict]:
    path = Path(config).expanduser()
    try:
        payload = load_projects_config_payload(path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        typer.echo(f"Could not read {path}: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if not isinstance(payload.get("projects"), list):
        typer.echo(f"{path}: 'projects' must be a list", err=True)
        raise typer.Exit(code=1)
    return path, payload


def _clean_term(raw: str) -> str:
    term = " ".join(str(raw).split()).lower()
    if not term:
        raise typer.BadParameter("a match term cannot be empty")
    if len(term) > _MAX_TERM:
        raise typer.BadParameter(f"a match term is at most {_MAX_TERM} characters")
    return term


def _nocfo_id(raw: Optional[str], flag: str) -> Optional[int] | str:
    """None = leave as is, "" = clear, int = set."""
    if raw is None:
        return None
    text = raw.strip()
    if text in ("", "none"):
        return ""
    if not text.isdigit() or int(text) <= 0:
        raise typer.BadParameter(f"{flag} must be a positive NoCFO numeric id, or 'none' to clear")
    return int(text)


@app.command("projects-show")
def projects_show(
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON (for apps).")] = False,
):
    """List project rules: customer, match terms and NoCFO mapping."""
    _, payload = _load(config)
    views = [_project_view(p) for p in payload["projects"] if isinstance(p, dict) and str(p.get("name", "")).strip()]
    if as_json:
        typer.echo(json.dumps({"schema_version": "1", "projects": views}, ensure_ascii=False))
        return
    for view in views:
        state = "" if view["enabled"] else " (disabled)"
        nocfo = (
            f" · NoCFO contact {view['nocfo_contact_id']}, product {view['nocfo_product_id']}"
            if view["nocfo_contact_id"] or view["nocfo_product_id"] else ""
        )
        typer.echo(f"{view['name']}{state} → {view['customer']}{nocfo}")
        typer.echo(f"  terms: {', '.join(view['match_terms']) or '(none)'}")
        if view["tracked_urls"]:
            typer.echo(f"  tracked URLs: {', '.join(view['tracked_urls'])}")


@app.command("projects-set")
def projects_set(
    project: Annotated[str, typer.Argument(help="Project name, as in timelog_projects.json.")],
    customer: Annotated[Optional[str], typer.Option(help="Customer this project bills to.")] = None,
    add_term: Annotated[Optional[list[str]], typer.Option("--add-term", help="Match term to add (repo, calendar word…). Repeatable.")] = None,
    remove_term: Annotated[Optional[list[str]], typer.Option("--remove-term", help="Match term to remove. Repeatable.")] = None,
    nocfo_contact_id: Annotated[Optional[str], typer.Option(help="NoCFO contact id, or 'none' to clear.")] = None,
    nocfo_product_id: Annotated[Optional[str], typer.Option(help="NoCFO product id, or 'none' to clear.")] = None,
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
    dry_run: Annotated[bool, typer.Option(help="Show the result; write nothing.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the edited project as JSON.")] = False,
):
    """Edit one project's rules without prompts. Only the fields you pass change."""
    adds = [_clean_term(t) for t in add_term or []]
    removes = [_clean_term(t) for t in remove_term or []]
    contact = _nocfo_id(nocfo_contact_id, "--nocfo-contact-id")
    product = _nocfo_id(nocfo_product_id, "--nocfo-product-id")
    new_customer = None if customer is None else " ".join(customer.split())
    if customer is not None and not new_customer:
        raise typer.BadParameter("--customer cannot be empty")
    if not (adds or removes or contact is not None or product is not None or new_customer):
        raise typer.BadParameter("nothing to change: pass --customer, --add-term, --remove-term or a NoCFO id")

    path, payload = _load(config)
    wanted = _norm(project)
    target = next(
        (p for p in payload["projects"] if isinstance(p, dict) and _norm(p.get("name", "")) == wanted),
        None,
    )
    if target is None:
        typer.echo(f"No project named {project!r} in {path}. Create it with `gittan projects` first.", err=True)
        raise typer.Exit(code=2)

    edited = dict(target)
    if new_customer:
        old = str(edited.get("customer", "")).strip() or str(edited.get("name", "")).strip()
        edited["customer"] = new_customer
        # default_client follows customer unless someone set it on purpose.
        if str(edited.get("default_client", "")).strip() in ("", old):
            edited["default_client"] = new_customer
    if adds or removes:
        terms = _str_list(edited.get("match_terms"))
        drop = {_norm(t) for t in removes}
        kept = [t for t in terms if _norm(t) not in drop]
        for term in adds:
            # Matching is literal (inner spaces count), so only an exact
            # duplicate is skipped; "weekly  meeting" does not cover "weekly meeting".
            if term not in {t.strip().lower() for t in kept}:
                kept.append(term)
        if not kept:
            raise typer.BadParameter("a project needs at least one match term; Gittan would stop finding its time")
        edited["match_terms"] = kept
    for key, value in (("nocfo_contact_id", contact), ("nocfo_product_id", product)):
        if value == "":
            edited.pop(key, None)
        elif value is not None:
            edited[key] = value

    try:
        normalize_profile(edited)  # validate only; the file keeps its own shape
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    changed = edited != target
    if changed and not dry_run:
        backup_projects_config_if_exists(path)
        target.clear()
        target.update(edited)
        save_projects_config_payload(path, payload)

    view = _project_view(edited)
    if as_json:
        typer.echo(json.dumps({"changed": changed, "dry_run": dry_run, "project": view}, ensure_ascii=False))
        return
    verb = "Would save" if dry_run else ("Saved" if changed else "No change")
    typer.echo(f"{verb}: {view['name']} → {view['customer']}")
    typer.echo(f"  terms: {', '.join(view['match_terms'])}")
    if view["nocfo_contact_id"] or view["nocfo_product_id"]:
        typer.echo(f"  NoCFO contact {view['nocfo_contact_id']}, product {view['nocfo_product_id']}")
