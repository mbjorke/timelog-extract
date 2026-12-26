"""Global git hooks + timelog path/scope configuration for `setup-global-timelog`."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import questionary
import typer
from rich import box
from rich.console import Console
from rich.table import Table

from core.config import gittan_data_dir
from core.git_project_bootstrap import discover_local_git_repos
from core.git_tool import git_available, git_command
from core.global_timelog_hook_script import HOOK_BODY
from outputs.cli_heroes import print_command_hero
from outputs.terminal_theme import STYLE_BORDER, STYLE_LABEL, STYLE_MUTED


def gittan_config_dir() -> Path:
    """Where the hook's own config lives — the Gittan data dir (GH-549).

    Resolved per call, not frozen at import: these were module-level constants
    built from ``Path.home()``, so ``gittan setup`` wrote the allowlist to
    ``~/.gittan`` while the hook read it from ``$GITTAN_HOME``. A scope file the
    hook cannot find is not a no-op — the hook treats a missing file as "no
    allowlist" and logs *every* repository.
    """
    return gittan_data_dir()


def gittan_scope_file() -> Path:
    """Repo allowlist the post-commit hook filters on (``$SCOPE_FILE``)."""
    return gittan_config_dir() / "timelog_repos.txt"


def gittan_filename_file() -> Path:
    """Configured timelog filename the hook reads (``$FILENAME_FILE``)."""
    return gittan_config_dir() / "timelog_filename"


def _run_git_config(args: list[str], *, dry_run: bool) -> None:
    if dry_run:
        return
    subprocess.run([git_command(), "config", "--global", *args], check=True, capture_output=True, text=True)


def _read_global_git_config(key: str) -> str:
    if not git_available():
        return ""
    completed = subprocess.run(
        ["git", "config", "--global", "--get", key],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _ensure_executable(path: Path, *, dry_run: bool) -> None:
    if dry_run:
        return
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR)


def _ensure_timelog_ignored(ignore_path: Path, *, dry_run: bool, timelog_entry: str = "TIMELOG.md") -> bool:
    existing = ignore_path.read_text(encoding="utf-8") if ignore_path.exists() else ""
    existing_lines = [line.strip() for line in existing.splitlines()]
    has_configured = timelog_entry in existing_lines
    has_default = "TIMELOG.md" in existing_lines
    if has_configured and has_default:
        return False
    if dry_run:
        return True
    with ignore_path.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        if not has_configured:
            handle.write(f"{timelog_entry}\n")
        if not has_default:
            handle.write("TIMELOG.md\n")
    return True


def _is_managed_hook(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        return "managed-by-gittan: global-timelog" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def _discover_git_repos(console: Console) -> list[Path]:
    candidates: list[Path] = []
    roots = [Path.cwd(), Path.home() / "Workspace", Path.home() / "Code", Path.home() / "Projects", Path.home() / "Developer"]
    seen_roots: set[Path] = set()
    console.print("[cyan]Scanning local directories for git repositories...[/cyan]")
    for root in roots:
        try:
            root = root.resolve()
        except OSError:
            continue
        if root in seen_roots or not root.exists() or not root.is_dir():
            continue
        seen_roots.add(root)
        discovered = discover_local_git_repos(root, max_depth=3, limit=None)
        console.print(f"[dim]- scanned {root} -> {len(discovered)} candidate repos[/dim]")
        candidates.extend(discovered)
        if len(candidates) >= 240:
            break
    unique = sorted({p.resolve() for p in candidates}, key=lambda p: str(p).lower())
    if not unique:
        console.print("[yellow]Repository scan found no candidates in common workspace roots.[/yellow]")
        return []
    filtered: list[Path] = []
    for p in unique:
        is_ancestor = any(q != p and p in q.parents for q in unique)
        if not is_ancestor:
            filtered.append(p)
    console.print(f"[green]Repository scan complete:[/green] {len(filtered[:120])} candidate repos available for selection.")
    return filtered[:120]


def _configure_timelog_scope_and_name(console, *, yes: bool, dry_run: bool) -> None:
    timelog_name = "TIMELOG.md"
    scope_mode = "all"
    selected: list[str] = []
    if not yes:
        while True:
            candidate = (
                questionary.text("Timelog file path inside each repo (relative path):", default="TIMELOG.md").ask()
                or "TIMELOG.md"
            ).strip()
            if os.path.isabs(candidate):
                console.print("[yellow]Error: Absolute paths are not allowed. Please enter a relative path.[/yellow]")
                continue
            if ".." in Path(candidate).parts:
                console.print("[yellow]Error: Parent directory components (..) are not allowed.[/yellow]")
                continue
            timelog_name = candidate
            break
        scope_mode = questionary.select(
            "Where should global timelog automation run?",
            choices=[
                "All repositories (fastest, recommended)",
                "Choose specific repositories (slower, advanced)",
            ],
        ).ask() or "All repositories (fastest, recommended)"
        if scope_mode.startswith("Choose specific"):
            repos = _discover_git_repos(console)
            if repos:
                selected = questionary.checkbox("Select repositories to include:", choices=[str(repo) for repo in repos]).ask() or []
            else:
                console.print(
                    "[yellow]No repositories found during scan.[/yellow] "
                    "Continuing safely with [bold]all repositories[/bold] scope."
                )
                scope_mode = "all"

    if dry_run:
        console.print(f"[yellow]Dry run:[/yellow] would set timelog file path to `{timelog_name}`.")
        if selected:
            console.print(f"[yellow]Dry run:[/yellow] would write {len(selected)} selected repos to {gittan_scope_file()}.")
        elif scope_mode.startswith("Choose specific"):
            console.print(f"[yellow]Dry run:[/yellow] would write empty allowlist to {gittan_scope_file()} (no repos selected).")
        else:
            console.print("[yellow]Dry run:[/yellow] would configure scope for all git repositories.")
        return

    gittan_config_dir().mkdir(parents=True, exist_ok=True)
    gittan_filename_file().write_text(timelog_name + "\n", encoding="utf-8")
    if selected:
        gittan_scope_file().write_text("\n".join(selected) + "\n", encoding="utf-8")
    elif scope_mode.startswith("Choose specific"):
        gittan_scope_file().write_text("", encoding="utf-8")
    elif gittan_scope_file().exists():
        gittan_scope_file().unlink()



def _display_path(value) -> str:
    """A path a human can read in a narrow terminal.

    Home is written as ``~``, which is both shorter and the form the operator
    would type. Only an exact home prefix is replaced, so a sibling directory
    like ``/Users/me-old`` is left alone.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    home = str(Path.home())
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text


def _current_status_table(
    *,
    hooks_path: str,
    excludes_file: str,
    hook_file: str,
    global_ignore: str,
    filename_config: str,
    scope_file: str,
) -> Table:
    """Status table for `setup-global-timelog`.

    Setting labels stay on one line; values fold. ``Timelog filename config``
    is the widest label and is what makes a 40-column terminal tight.
    """
    table = Table(title="Current global git status", box=box.ROUNDED)
    table.border_style = STYLE_BORDER
    table.header_style = f"bold {STYLE_LABEL}"
    table.add_column("Setting", style=STYLE_LABEL, no_wrap=True)
    # Fold rather than truncate: this table exists so the operator can check
    # where their hooks actually live before agreeing to change them, and in a
    # narrow terminal every value read "/Users/me…", which answers nothing.
    table.add_column("Current value", style=STYLE_MUTED, overflow="fold")
    table.add_row("core.hooksPath", hooks_path)
    table.add_row("core.excludesFile", excludes_file)
    table.add_row("Hook file", hook_file)
    table.add_row("Global ignore", global_ignore)
    table.add_row("Timelog filename config", filename_config)
    table.add_row("Repo scope file", scope_file)
    return table


def run_global_timelog_setup(console, *, yes: bool, dry_run: bool) -> None:
    """
    Configure global git hooks and global gitignore to enable repository-level timelogging.

    Depending on user confirmation, this will set `core.hooksPath` and `core.excludesFile`, install or update a managed `post-commit` hook, write timelog filename and scope configuration, and ensure the configured timelog filename (and the default "TIMELOG.md") are present in the global gitignore. When `dry_run` is true no changes are written; when `yes` is true prompts are skipped and defaults/confirmations are accepted.

    Parameters:
        console: Rich console-like object used for printing status and prompting the user.
        yes (bool): When true, skip interactive confirmations and accept default actions.
        dry_run (bool): When true, show the actions that would be taken without modifying files or git config.

    Raises:
        typer.Exit: Raised with code 0 if the user cancels; raised with a non-zero code on git or filesystem errors.
    """
    home = Path.home()
    hooks_dir = home / ".githooks"
    hook_path = hooks_dir / "post-commit"
    ignore_path = home / ".gitignore_global"
    current_hooks_path = _read_global_git_config("core.hooksPath")
    current_excludes_file = _read_global_git_config("core.excludesFile")

    print_command_hero(console, "setup-global-timelog")
    console.print(
        "This will configure global git hooks for commit-to-worklog automation. "
        "Recommended model: per-project files in `~/.gittan/worklogs/<project-id>.md` via project profile `worklog` paths."
    )
    table = _current_status_table(
        hooks_path=_display_path(current_hooks_path) or "(not set)",
        excludes_file=_display_path(current_excludes_file) or "(not set)",
        hook_file=_display_path(hook_path) if hook_path.exists() else "(missing)",
        global_ignore=_display_path(ignore_path) if ignore_path.exists() else "(missing)",
        filename_config=(
            _display_path(gittan_filename_file())
            if gittan_filename_file().exists()
            else "(missing)"
        ),
        scope_file=(
            _display_path(gittan_scope_file()) if gittan_scope_file().exists() else "(missing)"
        ),
    )
    console.print(table)
    if dry_run:
        console.print("[yellow]Dry run mode:[/yellow] no changes will be made.")
    if not (yes or questionary.confirm("Proceed with setup?", default=True).ask()):
        console.print("[yellow]Cancelled.[/yellow]")
        raise typer.Exit(code=0)

    try:
        if not dry_run:
            hooks_dir.mkdir(parents=True, exist_ok=True)
        _run_git_config(["core.hooksPath", str(hooks_dir)], dry_run=dry_run)
        if hook_path.exists():
            if _is_managed_hook(hook_path):
                current = hook_path.read_text(encoding="utf-8")
                if current != HOOK_BODY:
                    console.print("[green]Managed hook already present; updating to latest script.[/green]")
                    if not dry_run:
                        hook_path.write_text(HOOK_BODY, encoding="utf-8")
                else:
                    console.print("[green]Managed hook already present and up to date.[/green]")
            else:
                console.print("[yellow]Existing hook is not managed by Gittan, so overwrite confirmation is required.[/yellow]")
                overwrite = yes or questionary.confirm(
                    f"Hook already exists at {hook_path}. Overwrite with managed script?",
                    default=True,
                ).ask()
                if not overwrite:
                    console.print("[yellow]Skipped hook overwrite; keeping existing hook file.[/yellow]")
                elif not dry_run:
                    hook_path.write_text(HOOK_BODY, encoding="utf-8")
        elif not dry_run:
            hook_path.write_text(HOOK_BODY, encoding="utf-8")
        if not dry_run and hook_path.exists():
            _ensure_executable(hook_path, dry_run=dry_run)
        if not dry_run:
            ignore_path.touch(exist_ok=True)
        _run_git_config(["core.excludesFile", str(ignore_path)], dry_run=dry_run)
        _configure_timelog_scope_and_name(console, yes=yes, dry_run=dry_run)
        configured_timelog = gittan_filename_file().read_text(encoding="utf-8").splitlines()[0].strip() if gittan_filename_file().exists() else "TIMELOG.md"
        added_ignore = _ensure_timelog_ignored(ignore_path, dry_run=dry_run, timelog_entry=configured_timelog)
    except subprocess.CalledProcessError as exc:
        console.print(f"[red]Git config command failed:[/red] {exc}")
        if exc.stderr:
            console.print(exc.stderr.strip())
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        console.print(f"[red]File operation failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        "\n[green]Global timelog setup completed.[/green]"
        if not dry_run
        else "\n[green]Global timelog dry run completed.[/green]"
    )
    console.print(
        "Updated global gitignore with configured timelog filename and legacy `TIMELOG.md` fallback."
        if added_ignore
        else "Configured timelog filename and legacy `TIMELOG.md` fallback already present in global gitignore."
    )
    verify_hooks = _read_global_git_config("core.hooksPath") if not dry_run else str(hooks_dir)
    verify_excludes = _read_global_git_config("core.excludesFile") if not dry_run else str(ignore_path)
    console.print("\n[bold]Verify:[/bold]")
    console.print(f"- core.hooksPath = {verify_hooks or '(not set)'}")
    console.print(f"- core.excludesFile = {verify_excludes or '(not set)'}")
    if not dry_run and hook_path.exists():
        is_exec = bool(hook_path.stat().st_mode & stat.S_IXUSR)
        console.print(f"- post-commit executable = {'yes' if is_exec else 'no'}")
        timelog_name = gittan_filename_file().read_text(encoding="utf-8").splitlines()[0].strip() if gittan_filename_file().exists() else "TIMELOG.md"
        console.print(f"- timelog file inside repo = {timelog_name}")
        if gittan_scope_file().exists():
            repo_count = len([line for line in gittan_scope_file().read_text(encoding="utf-8").splitlines() if line.strip()])
            console.print(f"- repo scope = selected list ({repo_count} repos)")
        else:
            console.print("- repo scope = all git repositories")
        console.print("\nReference: `docs/runbooks/global-timelog-setup.md`")
