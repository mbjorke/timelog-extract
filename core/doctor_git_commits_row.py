"""Doctor row for the person's own local commits (``collectors/local_commits.py``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from rich.markup import escape
from rich.table import Table

from collectors.git_commits import configured_git_repo_paths, git_user_email
from collectors.local_commits import OFF_REASON, commit_repos, local_commits_enabled
from core.git_tool import git_available
from core.sources import GIT_COMMITS_SOURCE
from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, STYLE_MUTED, WARN_ICON


def _state(projects_config: Path, profiles: List[Dict[str, Any]], home: Path) -> tuple[str, str]:
    missing = [path for path in configured_git_repo_paths(profiles) if not path.exists()]
    if missing:
        return FAIL_ICON, f"git_repo path not found ({missing[0].name})"
    if not local_commits_enabled(projects_config):
        return NA_ICON, OFF_REASON
    if not git_available():
        return NA_ICON, "git is not installed"
    repos = commit_repos(profiles, home)
    if not repos:
        return NA_ICON, "No repositories found in your usual code folders"
    nameless = sum(not git_user_email(repo) for repo in repos)
    if nameless == len(repos):
        return WARN_ICON, "Set `git config --global user.email` so Gittan knows which commits are yours"
    return OK_ICON, f"Your own commits in {len(repos) - nameless} repo(s) on this computer"


def add_git_commits_row(table: Table, projects_config: Path, profiles: List[Dict[str, Any]], home: Path) -> None:
    icon, detail = _state(projects_config, profiles, home)
    table.add_row(GIT_COMMITS_SOURCE, icon, f"[{STYLE_MUTED}]{escape(detail)}[/{STYLE_MUTED}]")
