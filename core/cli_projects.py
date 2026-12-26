"""Typer commands: interactive projects management and projects lint."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated

import questionary
import typer

from core.cli_app import app
from core.cli_options import split_comma_separated_list
from core.config import default_projects_config_option, new_projects_config_payload
from core.projects_lint import lint_projects_config
from outputs.terminal_theme import (
    CLR_GREEN,
    CLR_VALUE_ORANGE,
    FAIL_ICON,
    OK_ICON,
    STYLE_BORDER,
    STYLE_LABEL,
    STYLE_MUTED,
    WARN_ICON,
)


def _match_terms_prompt_message(default_terms: list[str]) -> str:
    if default_terms:
        return "Match Terms (comma separated; press Enter to keep current/suggested terms):"
    return "Match Terms (comma separated):"


def _suggest_match_terms(project_name: str, customer_name: str) -> list[str]:
    """Return stable, low-noise default match terms for a new project."""
    candidates = [project_name.strip(), customer_name.strip()]
    terms: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = " ".join(candidate.split())
        lowered = normalized.lower()
        if lowered and lowered not in seen:
            terms.append(lowered)
            seen.add(lowered)
        for token in re.split(r"[\s_\-./]+", normalized):
            token = token.strip().lower()
            if len(token) < 3:
                continue
            if token not in seen:
                terms.append(token)
                seen.add(token)
    return terms


@app.command()
def projects(
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
):
    """Manage project profiles interactively."""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    config_path = Path(config).expanduser()

    if config_path.exists():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                data = {"projects": data}
        except Exception as e:
            console.print(f"{FAIL_ICON} [{CLR_VALUE_ORANGE}]Error reading config: {e}[/{CLR_VALUE_ORANGE}]")
            raise typer.Exit(code=1) from e
    else:
        data = new_projects_config_payload()

    def save():
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            console.print(f"{FAIL_ICON} [{CLR_VALUE_ORANGE}]Error writing config:[/{CLR_VALUE_ORANGE}] {exc}")
            raise typer.Exit(code=1) from exc
        console.print(f"{OK_ICON} [{CLR_GREEN}]Saved to {config_path}[/{CLR_GREEN}]")

    while True:
        action = questionary.select(
            "Project Management",
            choices=[
                "List Projects",
                "Add New Project",
                "Edit Project",
                "Remove Project",
                "Set Worklog Path",
                "Save & Exit",
                "Cancel",
            ],
        ).ask()

        if action == "Cancel" or not action:
            raise typer.Exit(code=130)

        if action == "Save & Exit":
            save()
            break

        if action == "List Projects":
            from rich import box
            table = Table(title="Project Profiles", box=box.ROUNDED)
            table.border_style = STYLE_BORDER
            table.header_style = f"bold {STYLE_LABEL}"
            table.add_column("Name (ID)", style=STYLE_LABEL)
            table.add_column("Customer", style=STYLE_LABEL)
            table.add_column("Match Terms", style=STYLE_MUTED)

            for p in data.get("projects", []):
                table.add_row(
                    p.get("name", "N/A"),
                    p.get("customer", p.get("name", "N/A")),
                    ", ".join(p.get("match_terms", [])),
                )
            console.print(table)

        if action == "Set Worklog Path":
            current_wl = data.get("worklog", "TIMELOG.md")
            new_wl = questionary.text("Worklog path:", default=current_wl).ask()
            if new_wl is None:
                raise typer.Exit(code=130)
            if new_wl:
                data["worklog"] = new_wl

        if action == "Add New Project" or action == "Edit Project":
            project = {}
            is_edit = action == "Edit Project"

            if is_edit:
                names = [p["name"] for p in data.get("projects", [])]
                if not names:
                    console.print(f"{WARN_ICON} [{CLR_VALUE_ORANGE}]No projects to edit.[/{CLR_VALUE_ORANGE}]")
                    continue
                target_name = questionary.select("Select project to edit:", choices=names).ask()
                if target_name is None:
                    raise typer.Exit(code=130)
                if not target_name:
                    continue
                project = next((p for p in data["projects"] if p["name"] == target_name), {})
                if not project:
                    console.print(f"{WARN_ICON} [{CLR_VALUE_ORANGE}]Selected project was not found.[/{CLR_VALUE_ORANGE}]")
                    continue

            name = project.get("name", "")
            if not is_edit:
                name = questionary.text("Project Name (unique ID):").ask()
                if name is None:
                    raise typer.Exit(code=130)
                if not name:
                    continue

            customer = questionary.text("Customer (display name):", default=project.get("customer", name)).ask()
            if customer is None:
                raise typer.Exit(code=130)

            default_match_terms = project.get("match_terms", [])
            if not is_edit and not default_match_terms:
                default_match_terms = _suggest_match_terms(name, customer)
            match_terms = questionary.text(
                _match_terms_prompt_message(default_match_terms),
                default=", ".join(default_match_terms),
            ).ask()
            if match_terms is None:
                raise typer.Exit(code=130)

            tracked_urls = questionary.text(
                "Tracked AI URLs (comma separated):",
                default=", ".join(project.get("tracked_urls", [])),
            ).ask()
            if tracked_urls is None:
                raise typer.Exit(code=130)

            email = questionary.text("Email filter (sender/receiver):", default=project.get("email", "")).ask()
            if email is None:
                raise typer.Exit(code=130)

            title = questionary.text("Invoice Title:", default=project.get("invoice_title", "")).ask()
            if title is None:
                raise typer.Exit(code=130)

            desc = questionary.text("Invoice Description:", default=project.get("invoice_description", "")).ask()
            if desc is None:
                raise typer.Exit(code=130)

            new_project = {
                "name": name,
                "customer": customer,
                "match_terms": split_comma_separated_list(match_terms),
                "tracked_urls": split_comma_separated_list(tracked_urls),
                "email": email,
                "invoice_title": title,
                "invoice_description": desc,
                "enabled": True,
            }

            if is_edit:
                idx = next(i for i, p in enumerate(data["projects"]) if p["name"] == target_name)
                data["projects"][idx] = new_project
            else:
                if "projects" not in data:
                    data["projects"] = []
                data["projects"].append(new_project)

            console.print(f"{OK_ICON} [{CLR_GREEN}]Project updated in memory.[/{CLR_GREEN}]")
            console.print(f"[{STYLE_MUTED}]Next: Select 'Save & Exit' to persist changes to disk.[/{STYLE_MUTED}]")

        if action == "Remove Project":
            names = [p["name"] for p in data.get("projects", [])]
            if not names:
                console.print(f"{WARN_ICON} [{CLR_VALUE_ORANGE}]No projects to remove.[/{CLR_VALUE_ORANGE}]")
                continue
            target_name = questionary.select("Select project to remove:", choices=names).ask()
            if target_name is None:
                raise typer.Exit(code=130)
            if not target_name:
                continue
            should_remove = questionary.confirm(f"Are you sure you want to remove '{target_name}'?").ask()
            if should_remove is None:
                raise typer.Exit(code=130)
            if should_remove is True:
                data["projects"] = [p for p in data["projects"] if p["name"] != target_name]
                console.print(f"{OK_ICON} [{CLR_GREEN}]Project removed from memory.[/{CLR_GREEN}]")
                console.print(f"[{STYLE_MUTED}]Next: Select 'Save & Exit' to persist changes to disk.[/{STYLE_MUTED}]")


@app.command("projects-lint")
def projects_lint(
    config: Annotated[str, typer.Option(help="Path to projects config file")] = default_projects_config_option(),
    strict: Annotated[bool, typer.Option(help="Exit non-zero when warnings exist")] = False,
):
    """Lint project config for overlapping terms and high-risk generic terms."""
    from rich.console import Console

    console = Console()
    config_path = Path(config).expanduser()
    try:
        warnings = lint_projects_config(config_path)
    except Exception as exc:
        console.print(f"{FAIL_ICON} [{CLR_VALUE_ORANGE}]Error reading config:[/{CLR_VALUE_ORANGE}] {exc}")
        raise typer.Exit(code=1) from exc

    if not warnings:
        console.print(f"{OK_ICON} [{CLR_GREEN}]projects-lint: PASS[/{CLR_GREEN}] no overlap/high-risk warnings.")
        return

    console.print(f"{WARN_ICON} [{CLR_VALUE_ORANGE}]projects-lint: WARN[/{CLR_VALUE_ORANGE}] {len(warnings)} warning(s)")
    for idx, warning in enumerate(warnings, start=1):
        console.print(f"{idx}. [{warning.severity}/{warning.code}] {warning.message}")

    if strict:
        raise typer.Exit(code=2)

