"""Project config bootstrap and safe multi-repo merge helpers for setup."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import questionary

from core.config import backup_projects_config_if_exists
from core.git_project_bootstrap import (
    RepoBootstrapSummary,
    build_repo_project_seed,
    discover_git_project_hints,
    discover_local_git_repos,
    merge_repo_project_seeds,
    suggest_bootstrap_root,
)

# Home-root scans need enough depth to reach clones under e.g. ~/Workspace/Client/…/repo.
# This is a directory-walk depth cap (not a repo count cap); `discover_local_git_repos` has no repo limit by default.
BOOTSTRAP_MAX_DEPTH = 6


@dataclass(frozen=True)
class ProjectsConfigBootstrapResult:
    status: str
    notes: str
    next_steps: list[str]
    merge_skipped: bool = False


def _count_named_projects(payload: dict | None) -> int:
    if not isinstance(payload, dict):
        return 0
    projects = payload.get("projects")
    if not isinstance(projects, list):
        return 0
    return sum(
        1
        for project in projects
        if isinstance(project, dict) and str(project.get("name", "")).strip()
    )


def _merge_skipped_next_steps(*, dry_run: bool) -> list[str]:
    steps = [
        "Run `gittan review` to map URL domains to project buckets.",
        "Run `gittan projects-audit` for match_terms and tracked_urls hygiene.",
        "Use `gittan projects` to edit profiles manually.",
    ]
    if dry_run:
        steps.append(
            "Apply skips repo merge on existing config. Use `gittan setup --bootstrap-repos` "
            "only if you intend to import local git repos (backup + confirmation before write)."
        )
    else:
        steps.append(
            "To import local git repos into this config, rerun with `gittan setup --bootstrap-repos`."
        )
    return steps


def _manual_project_defaults() -> tuple[str, str, str]:
    return "default-project", "Default Customer", "default"


def _project_bootstrap_notes(summary: RepoBootstrapSummary, *, dry_run: bool) -> str:
    prefix = "Would scan" if dry_run else "Scanned"
    fallback = " | fallback profile used" if summary.fallback_used else ""
    return (
        f"{prefix} {summary.root} | discovered={summary.discovered} | "
        f"added={summary.added} | updated={summary.updated} | skipped={summary.skipped}{fallback}"
    )


def _project_bootstrap_next_steps(
    summary: RepoBootstrapSummary,
    *,
    dry_run: bool = False,
    config_path: Path | None = None,
    has_projects: bool = False,
    bootstrap_repos: bool = False,
) -> list[str]:
    steps: list[str] = []
    has_buckets = has_projects or bool(
        summary.discovered and (summary.added + summary.updated or summary.fallback_used)
    )
    if dry_run:
        if config_path is not None:
            steps.append(f"Dry-run target: `{config_path}` — no config or worklog files were written.")
        if bootstrap_repos:
            steps.append(
                "Next: run `gittan setup --bootstrap-repos` without `--dry-run` when you are ready "
                "to merge repos (backup + confirmation required before write)."
            )
        else:
            steps.append(
                "Next: run `gittan setup` without `--dry-run` for non-destructive apply steps "
                "(existing project config is not merge-written unless you pass `--bootstrap-repos`)."
            )
    if has_buckets:
        steps.append("Then: run `gittan review` to map URL domains to imported project buckets.")
        steps.append("Optional: `gittan review --json` for read-only URL candidates (agents/scripts).")
    if not dry_run:
        steps.append("Run `gittan report --today --source-summary` once the imported projects look right.")
    if summary.skipped:
        steps.append("Use `gittan projects` to fill gaps for repos that were skipped or need broader `match_terms`.")
    if summary.discovered and summary.added + summary.updated:
        steps.append("Review imported `match_terms` in `gittan projects` so nearby repos classify cleanly in future reports.")
    return steps


def _default_seed_match_terms(project_name: str) -> list[str]:
    return [project_name.strip()] if project_name.strip() else []


def _slug_for_worklog(name: str) -> str:
    cleaned_src = (name or "").strip()
    raw = "".join(ch.lower() if ch.isalnum() else "-" for ch in cleaned_src)
    cleaned = "-".join(part for part in raw.split("-") if part) or "project"
    digest = hashlib.sha1(cleaned_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    return f"{cleaned}-{digest}"


def _default_project_worklog_path(*, config_path: Path, project_name: str) -> str:
    return str((config_path.parent / "worklogs" / f"{_slug_for_worklog(project_name)}.md").resolve())


def _provision_missing_project_worklog_paths(*, payload: dict, config_path: Path) -> list[Path]:
    """Fill missing per-project worklog paths and create files only if missing."""
    projects = payload.get("projects", [])
    if not isinstance(projects, list):
        return []

    touched: list[Path] = []
    for project in projects:
        if not isinstance(project, dict):
            continue
        name = str(project.get("name", "")).strip()
        if not name:
            continue
        worklog_raw = str(project.get("worklog", "")).strip()
        if not worklog_raw:
            worklog_raw = _default_project_worklog_path(config_path=config_path, project_name=name)
            project["worklog"] = worklog_raw
        worklog_path = Path(worklog_raw).expanduser()
        if not worklog_path.is_absolute():
            worklog_path = (config_path.parent / worklog_path).resolve()
        if worklog_path.exists():
            continue
        worklog_path.parent.mkdir(parents=True, exist_ok=True)
        worklog_path.touch()
        touched.append(worklog_path)
    return touched


def _choose_bootstrap_root_interactive(default_root: Path) -> Path:
    """Ask user for discovery root using smart presets + custom path."""
    candidates: list[tuple[str, Path]] = []
    for label, path in [
        ("Recommended (project-focused)", default_root),
        ("Workspace", Path.home() / "Workspace"),
        ("Projects", Path.home() / "Projects"),
        ("Code", Path.home() / "Code"),
        ("Home root (broad scan)", Path.home()),
    ]:
        resolved = path.expanduser()
        if resolved.exists() and resolved.is_dir() and all(existing != resolved for _lbl, existing in candidates):
            candidates.append((label, resolved))
    choices = [f"{label}: {path}" for label, path in candidates]
    choices.extend(["Enter custom path...", "Cancel setup"])
    picked = questionary.select(
        "Choose repo discovery root for project bootstrap:",
        choices=choices,
        default=choices[0] if choices else "Enter custom path...",
    ).ask()
    if picked == "Cancel setup":
        raise KeyboardInterrupt("setup cancelled by user")
    if picked == "Enter custom path...":
        while True:
            custom = (questionary.text("Custom repo discovery root:", default=str(default_root)).ask() or "").strip()
            if not custom:
                return default_root
            custom_path = Path(custom).expanduser()
            if custom_path.exists() and custom_path.is_dir():
                return custom_path
            print(f"Invalid directory: {custom_path}. Please choose an existing folder.")
    for label, path in candidates:
        if picked == f"{label}: {path}":
            return path
    return default_root


def _collect_customer_project_seeds(*, yes: bool) -> list[tuple[str, str]]:
    """Legacy helper kept for compatibility; setup no longer uses this flow."""
    return []


def _merge_customer_project_seeds(
    payload: dict,
    seeds: list[tuple[str, str]],
    *,
    config_path: Path | None = None,
) -> tuple[int, int]:
    """Merge seeds into existing projects safely (no destructive overwrite)."""
    if not seeds:
        return 0, 0

    projects = payload.setdefault("projects", [])
    if not isinstance(projects, list):
        raise ValueError("payload.projects must be a list")

    added = 0
    updated = 0
    for project_name, customer_name in seeds:
        name_clean = project_name.strip()
        customer_clean = customer_name.strip() or name_clean
        if not name_clean:
            continue

        target: dict | None = None
        for project in projects:
            if not isinstance(project, dict):
                continue
            if str(project.get("name", "")).strip().lower() == name_clean.lower():
                target = project
                break

        if target is None:
            projects.append(
                {
                    "name": name_clean,
                    "customer": customer_clean,
                    "worklog": _default_project_worklog_path(
                        config_path=config_path or Path.home() / ".gittan" / "timelog_projects.json",
                        project_name=name_clean,
                    ),
                    "match_terms": _default_seed_match_terms(name_clean),
                    "tracked_urls": [],
                    "email": "",
                    "invoice_title": "",
                    "invoice_description": "",
                    "enabled": True,
                }
            )
            added += 1
            continue

        changed = False
        existing_customer = str(target.get("customer", "")).strip()
        if not existing_customer:
            target["customer"] = customer_clean
            changed = True
        existing_terms = [str(term).strip() for term in target.get("match_terms", []) if str(term).strip()]
        if name_clean.lower() not in {term.lower() for term in existing_terms}:
            existing_terms.append(name_clean)
            target["match_terms"] = existing_terms
            changed = True
        if changed:
            updated += 1
    return added, updated


def ensure_projects_config(
    *,
    console,
    yes: bool,
    dry_run: bool,
    bootstrap_repos: bool = False,
    prompt_bootstrap_root: bool = False,
    bootstrap_root: str | None,
    config_path: Path,
    timestamped_backup_path_fn,
    looks_like_projects_config_fn,
) -> ProjectsConfigBootstrapResult:
    payload: dict | None = None
    had_valid_existing = False
    if config_path.exists():
        try:
            current_payload = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            current_payload = None
        if looks_like_projects_config_fn(current_payload):
            payload = dict(current_payload)
            had_valid_existing = _count_named_projects(payload) > 0
            console.print(f"[green]Project config exists:[/green] {config_path}")
        else:
            console.print(f"[yellow]Project config looks invalid:[/yellow] {config_path}")
            should_repair = yes or questionary.confirm(
                f"Backup and recreate minimal project config at {config_path}?",
                default=False,
            ).ask()
            if not should_repair:
                console.print("[yellow]Keeping current project config unchanged.[/yellow]")
                return ProjectsConfigBootstrapResult("ACTION_REQUIRED", "Invalid config left unchanged.", [])
            backup_path = timestamped_backup_path_fn(config_path)
            if dry_run:
                console.print(f"[yellow]Dry run:[/yellow] would create backup {backup_path}")
                console.print(f"[yellow]Dry run:[/yellow] would recreate {config_path}")
            else:
                shutil.copy2(config_path, backup_path)
                console.print(f"[green]Created backup:[/green] {backup_path}")

    if payload is None:
        should_create = yes or questionary.confirm(f"Create minimal project config at {config_path}?", default=True).ask()
        if not should_create:
            console.print("[yellow]Skipped project config bootstrap.[/yellow]")
            return ProjectsConfigBootstrapResult("SKIPPED", "Project config bootstrap skipped.", [])
        payload = {"projects": [], "git_commits": "on"}

    if had_valid_existing and not bootstrap_repos and not dry_run:
        console.print(
            "[yellow]Protected existing project config:[/yellow] repo bootstrap merge skipped "
            "to avoid overwriting tuned match_terms and tracked_urls."
        )
        count = _count_named_projects(payload)
        return ProjectsConfigBootstrapResult(
            "PASS",
            f"Repo merge skipped | existing projects={count}",
            _merge_skipped_next_steps(dry_run=False),
            merge_skipped=True,
        )

    if bootstrap_repos and had_valid_existing and not dry_run:
        console.print(
            "[bold yellow]Warning:[/bold yellow] Repo bootstrap merge will rewrite "
            f"{config_path.name} and may change match_terms on existing profiles."
        )
        should_merge = questionary.confirm(
            "Proceed with repo bootstrap merge (backup will be created first)?",
            default=False,
        ).ask()
        if not should_merge:
            console.print("[yellow]Skipped repo bootstrap merge; project config unchanged.[/yellow]")
            count = _count_named_projects(payload)
            return ProjectsConfigBootstrapResult(
                "SKIPPED",
                f"Repo merge skipped by user | existing projects={count}",
                _merge_skipped_next_steps(dry_run=False),
                merge_skipped=True,
            )

    root_path = Path(bootstrap_root).expanduser() if bootstrap_root else suggest_bootstrap_root(Path.cwd())
    if (not yes or prompt_bootstrap_root) and bootstrap_root is None:
        console.print("[dim]Tip: use a focused root for faster scans, or choose home root for maximum coverage.[/dim]")
        console.print("[dim]Naming hints: repos in kebab-case, customers as domains, branches as task/* or release/X.Y.Z.[/dim]")
        root_path = _choose_bootstrap_root_interactive(root_path)

    # Some terminal environments suppress Rich spinner rendering during prompts.
    # Emit explicit start/end lines so users still get progress visibility.
    console.print("[dim]Scanning local directories for git repositories...[/dim]")
    scan_started = time.perf_counter()
    with console.status("[bold blue]Scanning repositories for bootstrap...[/bold blue]", spinner="dots"):
        repos = discover_local_git_repos(root_path, max_depth=BOOTSTRAP_MAX_DEPTH, limit=None)
    scan_elapsed = time.perf_counter() - scan_started
    console.print(
        f"[dim]Repository scan complete: {len(repos)} candidate repos "
        f"(max_depth={BOOTSTRAP_MAX_DEPTH}, no repo cap; {scan_elapsed:.1f}s).[/dim]"
    )
    seeds = [seed for repo in repos if (seed := build_repo_project_seed(repo)) is not None]
    merged_payload, summary = merge_repo_project_seeds(payload, seeds, root=root_path)
    summary = RepoBootstrapSummary(
        root=summary.root,
        discovered=len(repos),
        added=summary.added,
        updated=summary.updated,
        skipped=summary.skipped + max(0, len(repos) - len(seeds)),
        fallback_used=summary.fallback_used,
    )

    if not seeds and not merged_payload.get("projects"):
        hints = discover_git_project_hints(Path.cwd())
        if hints is not None:
            project_name = hints.project_name
            customer = hints.customer
            keywords = ", ".join(hints.match_terms)
        else:
            project_name, customer, keywords = _manual_project_defaults()
        if not yes:
            project_name = questionary.text("Project name:", default=project_name).ask() or project_name
            customer = questionary.text("Customer name:", default=customer).ask() or customer
            keywords = questionary.text("Match terms (comma separated):", default=keywords).ask() or keywords
        merged_payload["projects"] = [
            {
                "name": project_name,
                "customer": customer,
                "worklog": _default_project_worklog_path(config_path=config_path, project_name=project_name),
                "match_terms": [k.strip() for k in keywords.split(",") if k.strip()],
                "tracked_urls": [],
                "email": "",
                "invoice_title": "",
                "invoice_description": "",
                "enabled": True,
            }
        ]
        summary = RepoBootstrapSummary(root=root_path, discovered=0, added=0, updated=0, skipped=0, fallback_used=True)

    seed_note = ""

    if dry_run:
        if had_valid_existing and not bootstrap_repos:
            console.print(
                "[yellow]Dry run:[/yellow] existing project config is protected — apply would "
                "skip repo merge unless you pass `--bootstrap-repos`."
            )
            console.print(_project_bootstrap_notes(summary, dry_run=True) + seed_note)
            if summary.added or summary.updated:
                console.print(
                    "[yellow]Dry run:[/yellow] with `--bootstrap-repos`, merge would change "
                    f"added={summary.added} updated={summary.updated} (backup required before write)."
                )
            console.print(
                "[yellow]Dry run:[/yellow] would NOT write timelog_projects.json (protected existing config)."
            )
            next_steps = _merge_skipped_next_steps(dry_run=True)
            return ProjectsConfigBootstrapResult(
                "PASS (dry-run)",
                _project_bootstrap_notes(summary, dry_run=True) + seed_note + " | merge skipped",
                next_steps,
                merge_skipped=True,
            )
        console.print(f"[yellow]Dry run:[/yellow] would write merged project config to {config_path}")
        next_steps = _project_bootstrap_next_steps(
            summary,
            dry_run=True,
            config_path=config_path,
            has_projects=bool(merged_payload.get("projects")),
            bootstrap_repos=bootstrap_repos,
        )
        return ProjectsConfigBootstrapResult(
            "PASS (dry-run)",
            _project_bootstrap_notes(summary, dry_run=True) + seed_note,
            next_steps,
        )

    if config_path.exists():
        backup_path = backup_projects_config_if_exists(config_path)
        if backup_path:
            console.print(f"[green]Created backup:[/green] {backup_path}")

    _provision_missing_project_worklog_paths(payload=merged_payload, config_path=config_path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(merged_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    console.print(f"[green]Saved merged project config:[/green] {config_path}")
    next_steps = _project_bootstrap_next_steps(
        summary,
        dry_run=False,
        config_path=config_path,
        has_projects=bool(merged_payload.get("projects")),
        bootstrap_repos=bootstrap_repos,
    )
    return ProjectsConfigBootstrapResult(
        "PASS",
        _project_bootstrap_notes(summary, dry_run=False) + seed_note,
        next_steps,
    )
