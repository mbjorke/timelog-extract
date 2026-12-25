"""Doctor row for a computer with code on it but no git.

Gittan works without git, so the row is only there when git would help: someone
keeps code projects and git is missing. What git adds is the project's address on
GitHub, which tells Gittan which project the work in a folder belongs to. Local
commits are only a comparison column (``gittan report --git``), so the row never
promises more hours.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from core.git_project_bootstrap import discover_local_git_repos, local_repo_scan_specs
from core.git_tool import git_available

ROW_NAME = "Git"
# Files that sit at the top of a code project in the common languages.
PROJECT_MARKS = (
    ".git", "package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod",
    "composer.json", "Gemfile", "pom.xml", "build.gradle", "Package.swift", "pubspec.yaml",
)


def code_projects() -> tuple[int, int]:
    """(code projects found, how many of them already have git history)."""
    home = Path.home().resolve()
    found = {
        path
        for root, depth in local_repo_scan_specs()
        for path in discover_local_git_repos(root, max_depth=depth, marks=PROJECT_MARKS)
        if path != home
    }
    return len(found), sum((path / ".git").exists() for path in found)


def add_git_row(table: Any, *, warn_icon: str, style_muted: str) -> None:
    if git_available():
        return
    total, with_history = code_projects()
    if total == 0:
        return
    table.add_row(
        ROW_NAME, warn_icon,
        f"[{style_muted}]git is not installed: {total} code project(s), {with_history} with git history[/{style_muted}]",
    )


def open_git_installer() -> bool:
    """Open Apple's own install dialog. The person decides there; nothing is installed by us.

    False where there is no such dialog, or it could not be opened.
    """
    if sys.platform != "darwin":
        return False
    try:
        done = subprocess.run(["/usr/bin/xcode-select", "--install"], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0
