"""Read git commit timestamps from a local repo for the Git-only time estimate."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, NamedTuple

from core.git_tool import git_command


class Commit(NamedTuple):
    at: datetime
    subject: str


def git_user_email(repo_path: Path) -> str:
    """Return git user.email configured in repo, or empty string."""
    try:
        r = subprocess.run(
            [git_command(), "-C", str(repo_path), "config", "user.email"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        return (r.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read_commits(
    repo_path: Path,
    dt_from: datetime,
    dt_to: datetime,
    *,
    email: str = "",
    all_branches: bool = False,
) -> List[Commit]:
    """Commits written in [dt_from, dt_to], by ``email`` when one is given. Merges are left out.

    git filters on when a commit was last rewritten, which is never before it was
    written, so git only gets the lower bound and the rest is checked here.
    """
    refs = ["HEAD", "--branches"] if all_branches else ["HEAD"]
    try:
        r = subprocess.run(
            [
                git_command(), "-C", str(repo_path), "log", "--no-merges", "--no-show-signature",
                "--format=%aI%x1f%ae%x1f%s", f"--since={dt_from.isoformat()}", *refs,
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    commits: List[Commit] = []
    for line in (r.stdout or "").split("\n"):
        written, _, rest = line.partition("\x1f")
        author, _, subject = rest.partition("\x1f")
        if email and author.strip().lower() != email.lower():
            continue
        try:
            at = datetime.fromisoformat(written.replace("Z", "+00:00"))
        except ValueError:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if dt_from <= at <= dt_to:
            commits.append(Commit(at, subject.strip()))
    return commits


def configured_git_repo_paths(profiles: List[Dict[str, Any]]) -> List[Path]:
    paths: list[Path] = []
    for profile in profiles:
        git_repo = profile.get("git_repo")
        if not git_repo:
            continue
        repo_paths = [git_repo] if isinstance(git_repo, str) else list(git_repo)
        for raw in repo_paths:
            paths.append(Path(str(raw)).expanduser())
    return paths


def git_commits_collector_status(
    profiles: List[Dict[str, Any]],
    *,
    local_tz: Any,
    dt_from: datetime,
    dt_to: datetime,
    git_enabled: bool,
    make_event_fn: Any,
    source_name: str,
) -> Dict[str, Any]:
    """collector_status row for Git commits (--git comparison column)."""
    repo_paths = configured_git_repo_paths(profiles)
    if not repo_paths:
        return {
            "enabled": False,
            "reason": "No profile has git_repo configured",
            "events": 0,
        }
    missing = [p for p in repo_paths if not p.is_dir()]
    if missing:
        return {
            "enabled": False,
            "reason": f"git_repo is not a directory ({missing[0].name})",
            "events": 0,
        }
    if not git_enabled:
        return {
            "enabled": False,
            "reason": "Pass --git on report to include Git-only hours column",
            "events": 0,
        }
    event_count = 0
    for profile in profiles:
        git_repo = profile.get("git_repo")
        if not git_repo:
            continue
        repo_paths_profile = [git_repo] if isinstance(git_repo, str) else list(git_repo)
        for raw in repo_paths_profile:
            repo = Path(str(raw)).expanduser()
            if not repo.exists():
                continue
            events = collect_git_commit_timestamps(
                repo_path=repo,
                local_tz=local_tz,
                make_event_fn=make_event_fn,
                project=str(profile.get("name") or ""),
                source_name=source_name,
                dt_from=dt_from,
                dt_to=dt_to,
            )
            event_count += len(events)
    if event_count == 0:
        return {
            "enabled": True,
            "reason": "git_repo configured; no commits in report window",
            "events": 0,
        }
    return {"enabled": True, "reason": "", "events": event_count}


def collect_git_commit_timestamps(
    repo_path: Path,
    local_tz: Any,
    make_event_fn: Any,
    project: str,
    source_name: str,
    *,
    dt_from: datetime,
    dt_to: datetime,
) -> List[Dict[str, Any]]:
    """Return events from git commit timestamps for a single repo in [dt_from, dt_to]."""
    if not repo_path.exists():
        return []
    return [
        make_event_fn(source_name, commit.at.astimezone(local_tz), f"git commit ({repo_path.name})", project)
        for commit in read_commits(repo_path, dt_from, dt_to, email=git_user_email(repo_path))
    ]
