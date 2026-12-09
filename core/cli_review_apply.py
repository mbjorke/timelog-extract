"""Prompt-free source mapping: `gittan review-apply`.

The interactive `gittan review` / `gittan map` menus cannot run inside an app.
This command takes the same decisions on the command line so the Gittan web
view (hive) can link an unmapped source to a project:

- ``--url-key HOST`` adds the URL key from ``gittan review --json`` to the
  project's ``tracked_urls`` (same rule as review's bulk apply).
- ``--repo owner/name`` adds the GitHub slug from ``new_remote_repositories``
  to the project's ``match_terms`` (same rule as map's "Map to existing").
- ``--create`` makes the project first when it does not exist yet (map's
  "Add as new project"), with ``--customer`` as its customer value.

Only the named fields change; every other key in an existing profile is left
exactly as it was. A timestamped backup is written before each save.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Annotated, Optional

import typer

from core.cli_app import app
from core.cli_projects_edit import _load, _norm, _project_view, _str_list
from core.config import (
    apply_rule_to_project,
    backup_projects_config_if_exists,
    default_projects_config_option,
    normalize_profile,
    save_projects_config_payload,
)
from core.github_slug_match import is_plausible_github_slug
from core.triage_domain_signals import is_generic_triage_domain

_MAX_VALUE = 200
_URL_KEY = re.compile(r"[a-z0-9][a-z0-9.\-]*\.[a-z0-9.\-]+(?::\d+)?(?:/[^\s\"'<>\\]*)?")


def _clean_url_key(raw: str) -> str:
    key = str(raw).strip()
    for prefix in ("https://", "http://"):
        if key.lower().startswith(prefix):
            key = key[len(prefix):]
    host, sep, rest = key.rstrip("/").partition("/")
    host = host.lower().removeprefix("www.")
    key = f"{host}{sep}{rest}"
    if not key or len(key) > _MAX_VALUE or not _URL_KEY.fullmatch(key):
        raise typer.BadParameter(f"{raw!r} is not a URL key such as example.com or example.com/path")
    if not sep and is_generic_triage_domain(host):
        # A bare google.com or github.com would pull every visit into one project.
        raise typer.BadParameter(f"{key} is too broad to map on its own; pick a more specific URL key")
    return key


def _clean_repo(raw: str) -> str:
    slug = str(raw).strip().lower()
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if slug.startswith(prefix):
            slug = slug[len(prefix):]
    slug = slug.removesuffix(".git").strip("/")
    if not slug or len(slug) > _MAX_VALUE or not is_plausible_github_slug(slug):
        raise typer.BadParameter(f"{raw!r} is not a GitHub repo such as owner/name")
    return slug


def _merge(values: list[str], additions: list[str]) -> tuple[list[str], list[str]]:
    """Append what is new (case-insensitive); return (merged list, the values actually added)."""
    have = {v.strip().lower() for v in values}
    added: list[str] = []
    merged = list(values)
    for value in additions:
        if value.lower() in have:
            continue
        have.add(value.lower())
        merged.append(value)
        added.append(value)
    return merged, added


@app.command("review-apply")
def review_apply(
    project: Annotated[str, typer.Argument(help="Project name, as in timelog_projects.json.")],
    url_key: Annotated[
        Optional[list[str]],
        typer.Option("--url-key", help="URL key from `gittan review --json` to track on the project. Repeatable."),
    ] = None,
    repo: Annotated[
        Optional[list[str]],
        typer.Option("--repo", help="GitHub repo (owner/name) to match on the project. Repeatable."),
    ] = None,
    create: Annotated[bool, typer.Option(help="Create the project if it does not exist yet.")] = False,
    customer: Annotated[Optional[str], typer.Option(help="With --create: the new project's customer value.")] = None,
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
    dry_run: Annotated[bool, typer.Option(help="Show the result; write nothing.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON (for apps).")] = False,
):
    """Link unmapped URL hosts and repos to a project without prompts."""
    keys = [_clean_url_key(k) for k in url_key or []]
    repos = [_clean_repo(r) for r in repo or []]
    if not keys and not repos:
        raise typer.BadParameter("nothing to link: pass --url-key or --repo")
    name = " ".join(str(project).split())
    if not name or len(name) > _MAX_VALUE or name.startswith("-"):
        raise typer.BadParameter("project name must be 1-200 characters and not start with '-'")
    new_customer = " ".join(customer.split()) if customer is not None else None
    if customer is not None and not new_customer:
        raise typer.BadParameter("--customer cannot be empty")
    if new_customer and not create:
        raise typer.BadParameter("--customer only applies with --create; use `gittan projects-set` to change it")

    path, payload = _load(config)
    wanted = _norm(name)
    target = next(
        (p for p in payload["projects"] if isinstance(p, dict) and _norm(p.get("name", "")) == wanted),
        None,
    )
    created = target is None
    if created and not create:
        typer.echo(f"No project named {name!r} in {path}. Pass --create to make it.", err=True)
        raise typer.Exit(code=2)

    work = copy.deepcopy(payload)
    if created:
        # Same new-profile shape as `gittan map` → "Add as new project".
        apply_rule_to_project(work, project_name=name, rule_type="match_terms", rule_value=name, customer=new_customer)
        edited = work["projects"][-1]
    else:
        index = payload["projects"].index(target)
        edited = work["projects"][index]

    urls, added_urls = _merge(_str_list(edited.get("tracked_urls")), keys)
    terms, added_repos = _merge(_str_list(edited.get("match_terms")), repos)
    if added_urls:
        edited["tracked_urls"] = urls
    if added_repos:
        edited["match_terms"] = terms
    try:
        normalize_profile(dict(edited))  # validate only; the file keeps its own shape
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    changed = created or bool(added_urls or added_repos)
    if changed and not dry_run:
        backup_projects_config_if_exists(path)
        save_projects_config_payload(path, work)

    view = _project_view(edited)
    result = {
        "changed": changed,
        "created": created,
        "dry_run": dry_run,
        "added": {"tracked_urls": added_urls, "match_terms": added_repos},
        "project": view,
    }
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False))
        return
    verb = "Would save" if dry_run else ("Saved" if changed else "No change")
    typer.echo(f"{verb}: {view['name']} → {view['customer']}{' (new project)' if created else ''}")
    for value in added_urls:
        typer.echo(f"  + tracked URL: {value}")
    for value in added_repos:
        typer.echo(f"  + match term: {value}")
