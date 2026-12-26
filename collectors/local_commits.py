"""The person's own commits in the git repositories on this computer.

Someone who writes code in an editor Gittan cannot read still leaves commits. A
commit says that work was done, not how long it took, so each one only gets the
short time every weak trace gets (``min_session_passive``).

Switched by ``"git_commits"`` in ``timelog_projects.json``. It is on until there is
a config, and every new config is saved with it on. A config from before this source
existed has no such line and keeps it off: commits would add hours to days that
person has already counted.

Only commits by the repository's own ``user.email`` count. A repository without one
is skipped, because there is no telling whose commits they are.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List

from collectors.git_commits import configured_git_repo_paths, git_user_email, read_commits
from core.config import gittan_data_dir, load_projects_config_payload
from core.git_project_bootstrap import iter_workspace_git_repos
from core.repo_slug import path_attribution_anchor
from core.sources import GIT_COMMITS_SOURCE

OFF_REASON = 'Off. Set "git_commits": "on" in timelog_projects.json to count your own commits'


def local_commits_enabled(projects_config: Any) -> bool:
    try:
        payload = load_projects_config_payload(Path(projects_config).expanduser())
    except (OSError, ValueError, TypeError):
        return False  # a config that cannot be read must not add hours
    return str(payload.get("git_commits", "off")).strip().lower() == "on"


def commit_repos(profiles: Iterable[Dict[str, Any]], home: Path) -> List[Path]:
    """Repositories in the usual code folders, plus those a project names itself."""
    repos: Dict[Path, None] = {}
    for path in [*configured_git_repo_paths(list(profiles)), *iter_workspace_git_repos(home)]:
        try:
            repos[path.resolve()] = None
        except OSError:
            continue
    data_dir = gittan_data_dir().resolve()
    return [repo for repo in repos if repo != data_dir and repo.is_dir()]


def _project_by_path(profiles: Iterable[Dict[str, Any]]) -> Dict[Path, str]:
    named: Dict[Path, str] = {}
    for profile in profiles:
        for path in configured_git_repo_paths([profile]):
            named.setdefault(path.resolve(), str(profile.get("name") or ""))
    return named


def collect_local_commits(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    home: Path,
    local_tz: Any,
    classify_project: Callable,
    make_event: Callable,
) -> List[Dict[str, Any]]:
    named = _project_by_path(profiles)
    events: List[Dict[str, Any]] = []
    seen: set = set()
    for repo in commit_repos(profiles, home):
        email = git_user_email(repo)
        if not email:
            continue
        commits = read_commits(repo, dt_from, dt_to, email=email, all_branches=True)
        if not commits:
            continue
        anchor = path_attribution_anchor(repo) or {}
        folder = repo.name
        # The repository decides the project. A commit's subject can name another customer.
        project = named.get(repo) or classify_project(f"{anchor.get('repo', '')} {folder}".strip(), profiles)
        for commit in commits:
            # A worktree or second clone holds the same commits, a rebase leaves a copy.
            key = (commit.at, commit.subject)
            if key in seen:
                continue
            seen.add(key)
            at = commit.at.astimezone(local_tz)
            events.append(
                make_event(
                    GIT_COMMITS_SOURCE,
                    at,
                    f"[{folder}] {commit.subject}",
                    project,
                    # One "session" per folder and day, so the person can say who the day was for.
                    anchors={**anchor, "session": f"git-{folder}-{at.date().isoformat()}"},
                )
            )
    return events
