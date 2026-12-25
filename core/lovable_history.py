"""What was done in the person's Lovable projects, kept in ``~/.gittan/lovable/history.json``.

One line per prompt the person sent (time only) and one per change Lovable made
(time and its own short title, "Added booking form"). The prompt text and
Lovable's answers are read to find the times and then dropped: never stored,
never shown.

Lovable's message list does not say *who* wrote a prompt. In a project that
belongs to someone else, a prompt may be the customer's own. So only projects
the person owns count by default; others are listed and can be switched on.

Reading is incremental. A page of messages is large (Lovable sends its whole
answers along), so a project is asked again only when it has changed, and older
history is filled in page by page until it covers the asked-for period.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional

from core.lovable_account import LovableClient, load_account, save_account
from core.mcp_http_client import McpRefused

DIR_NAME = "lovable"
FILE_NAME = "history.json"
MESSAGES_PER_PAGE = 20
EDITS_PER_PAGE = 50
PROJECTS_PER_PAGE = 100
#: A report asks Lovable at most this often; in between it reads the file.
FRESH_SECONDS = 600
#: How long one report may wait for Lovable. The rest is read the next time.
REPORT_BUDGET_SECONDS = 20.0

#: Titles Lovable gives when it has nothing to say about a change.
EMPTY_TITLES = frozenset({"changes", "work in progress", "update plan", "lovable update"})

_SYNC_LOCK = Lock()


class _OutOfTime(Exception):
    pass


def history_path(data_dir: Path) -> Path:
    return Path(data_dir) / DIR_NAME / FILE_NAME


def parse_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        ts = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _stamp(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_history(data_dir: Path) -> Dict[str, Any]:
    try:
        data = json.loads(history_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    data["projects"] = {k: v for k, v in data["projects"].items() if isinstance(v, dict)}
    return data


def _save_history(data_dir: Path, history: Dict[str, Any]) -> None:
    path = history_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".history-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(history, fh, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def project_counts(project_id: str, project: Dict[str, Any], account: Dict[str, Any]) -> bool:
    """Whether prompts in this project count as the person's own work."""
    choices = account.get("projects")
    choice = choices.get(project_id) if isinstance(choices, dict) else None
    if isinstance(choice, bool):
        return choice
    return bool(project.get("owned"))


def set_project_counts(project_id: str, counts: bool, data_dir: Optional[Path] = None) -> None:
    account = load_account(data_dir)
    choices = account.get("projects")
    account["projects"] = {**(choices if isinstance(choices, dict) else {}), project_id: bool(counts)}
    save_account(account, data_dir)


def project_names(data_dir: Path) -> Dict[str, str]:
    """Project id -> name, for every project Lovable listed (also those that do not count)."""
    return {
        project_id: str(project["name"])
        for project_id, project in load_history(data_dir)["projects"].items()
        if project.get("name")
    }


def history_summary(data_dir: Path) -> Dict[str, int]:
    account = load_account(data_dir)
    counted = not_counted = prompts = 0
    for project_id, project in load_history(data_dir)["projects"].items():
        if project_counts(project_id, project, account):
            counted += 1
            prompts += len(project.get("prompts") or {})
        else:
            not_counted += 1
    return {"projects": counted, "not_counted": not_counted, "prompts": prompts}


def _rows(answer: Dict[str, Any], *names: str) -> List[Dict[str, Any]]:
    for name in ("data", *names):
        rows = answer.get(name)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def _next_cursor(answer: Dict[str, Any]) -> str:
    pagination = answer.get("pagination")
    if not isinstance(pagination, dict) or not pagination.get("has_more"):
        return ""
    return str(pagination.get("next_cursor") or "")


class _Sync:
    def __init__(self, data_dir: Path, since: datetime, client: LovableClient, budget: Optional[float]) -> None:
        self.data_dir = data_dir
        self.since = since
        self.client = client
        self.deadline = None if budget is None else time.monotonic() + budget
        self.history = load_history(data_dir)
        self.user_id = str(client.account.get("user_id") or "")

    def call(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise _OutOfTime
        return self.client.call(tool, {k: v for k, v in arguments.items() if v not in (None, "")})

    def workspaces(self) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        cursor = ""
        while True:
            answer = self.call("list_workspaces", {"limit": 100, "cursor": cursor})
            found.extend(_rows(answer, "workspaces"))
            cursor = _next_cursor(answer)
            if not cursor:
                return found

    def list_projects(self) -> List[str]:
        """Refresh names and ids; returns the projects touched since ``since``."""
        recent: List[str] = []
        for workspace in self.workspaces():
            cursor = ""
            while True:
                answer = self.call(
                    "list_projects",
                    {"workspace_id": workspace.get("id"), "limit": PROJECTS_PER_PAGE, "cursor": cursor},
                )
                for row in _rows(answer, "projects"):
                    project_id = str(row.get("id") or "").lower()
                    if not project_id:
                        continue
                    project = self.history["projects"].setdefault(project_id, {})
                    project["name"] = str(row.get("name") or "").strip()
                    project["workspace"] = str(workspace.get("name") or "").strip()
                    project["owned"] = bool(self.user_id) and row.get("owner_id") == self.user_id
                    project["edited_at"] = str(row.get("last_edited_at") or "")
                    edited = parse_time(project["edited_at"])
                    if edited is not None and edited >= self.since:
                        recent.append(project_id)
                cursor = _next_cursor(answer)
                if not cursor:
                    break
        return recent

    @staticmethod
    def _prompts_on(rows: List[Dict[str, Any]]) -> tuple[Dict[str, str], Optional[datetime]]:
        """The prompts of one page, and the oldest time on it."""
        prompts: Dict[str, str] = {}
        oldest = None
        for row in rows:
            ts = parse_time(row.get("created_at"))
            message_id = str(row.get("message_id") or "")
            if ts is None or not message_id:
                continue
            oldest = ts if oldest is None else min(oldest, ts)
            if row.get("role") != "user":
                continue
            prompts[message_id] = _stamp(ts)
        return prompts, oldest

    def _next_part(self, project: Dict[str, Any], left: str, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """One page of a walk whose unfinished part is kept under ``left``."""
        try:
            return self.call(tool, arguments)
        except McpRefused:
            # The place to go on from may no longer be valid: start over next time.
            project.pop(left, None)
            raise

    def _read_prompts(self, project_id: str, project: Dict[str, Any]) -> None:
        def page(cursor: str) -> Dict[str, Any]:
            arguments = {"project_id": project_id, "limit": MESSAGES_PER_PAGE, "cursor": cursor}
            return self._next_part(project, "prompts_left", "list_messages", arguments)

        def read_new(cursor: str, fresh: Dict[str, str]) -> None:
            """Pages from ``cursor``, until they meet what is already stored.

            Kept aside under ``prompts_left`` until they do: among the stored ones they
            would leave a gap that no later read would notice.
            """
            stored = project.setdefault("prompts", {})
            first_time = "covered_from" not in project
            covered = parse_time(project.get("covered_from"))
            while True:
                answer = page(cursor)
                found, oldest = self._prompts_on(_rows(answer, "messages"))
                fresh.update(found)
                cursor = _next_cursor(answer)
                reached = any(message_id in stored for message_id in found) or (
                    covered is not None and oldest is not None and oldest <= covered
                )
                if first_time or reached or not cursor:
                    break
                project["prompts_left"] = {"cursor": cursor, "prompts": fresh}
            stored.update(fresh)
            project.pop("prompts_left", None)
            if first_time or not cursor:
                project["older_cursor"] = cursor
                project["covered_from"] = _stamp(oldest) if cursor and oldest else ""

        # A walk that was cut short is finished first, so that the newest pages meet it.
        if left := project.get("prompts_left"):
            read_new(left["cursor"], left["prompts"])
        read_new("", {})

        # Older pages, until the asked-for period is covered. "" means all of it.
        while project.get("older_cursor") and project.get("covered_from"):
            covered = parse_time(project["covered_from"])
            if covered is None or covered <= self.since:
                break
            answer = page(project["older_cursor"])
            found, oldest = self._prompts_on(_rows(answer, "messages"))
            project["prompts"].update(found)
            project["older_cursor"] = _next_cursor(answer)
            if oldest is not None and project["older_cursor"]:
                project["covered_from"] = _stamp(oldest)
            else:
                project["covered_from"] = ""

    def _read_changes(self, project_id: str, project: Dict[str, Any]) -> None:
        """Lovable's own title per change. Pushes from GitHub are not Lovable work."""
        # A walk that was cut short is finished first, as for the prompts.
        if left := project.get("changes_left"):
            self._read_changes_from(project_id, project, left["cursor"], left["started"])
        self._read_changes_from(project_id, project, "", _stamp(datetime.now(timezone.utc)))

    def _read_changes_from(self, project_id: str, project: Dict[str, Any], cursor: str, started: str) -> None:
        changes = project.setdefault("changes", {})
        titled_from, titled_to = parse_time(project.get("titled_from")), parse_time(project.get("titled_to"))
        enough = self.since
        if titled_from is not None and titled_from <= self.since and titled_to is not None:
            # Read again from a day before the last read: a change that was still
            # being made then has got its title since.
            enough = titled_to - timedelta(days=1)
        while True:
            arguments = {"project_id": project_id, "limit": EDITS_PER_PAGE, "cursor": cursor}
            answer = self._next_part(project, "changes_left", "list_edits", arguments)
            times = []
            for row in _rows(answer, "edits"):
                ts = parse_time(row.get("created_at"))
                if ts is None:
                    continue
                times.append(ts)
                title = " ".join(str(row.get("commit_message") or "").split("\n", 1)[0].split())
                if row.get("type") == "ai_update" and title and title.casefold() not in EMPTY_TITLES:
                    changes[str(row.get("id") or _stamp(ts))] = {"at": _stamp(ts), "title": title[:120]}
            cursor = _next_cursor(answer)
            oldest = min(times) if times else None
            if not cursor or oldest is None or oldest <= enough:
                break
            project["changes_left"] = {"cursor": cursor, "started": started}
        project.pop("changes_left", None)
        project["titled_from"] = _stamp(min(self.since, titled_from) if titled_from else self.since)
        project["titled_to"] = started

    def _is_current(self, project: Dict[str, Any]) -> bool:
        if project.get("read_at_edit") != project.get("edited_at") or "covered_from" not in project:
            return False
        covered = parse_time(project["covered_from"])
        return project["covered_from"] == "" or (covered is not None and covered <= self.since)

    def run(self) -> Dict[str, Any]:
        """Read what is new. ``complete`` is False when the time ran out."""
        started = datetime.now(timezone.utc)
        complete = False
        try:
            for project_id in self.list_projects():
                project = self.history["projects"][project_id]
                if not project_counts(project_id, project, self.client.account) or self._is_current(project):
                    continue
                self._read_prompts(project_id, project)
                self._read_changes(project_id, project)
                project["read_at_edit"] = project["edited_at"]
            complete = True
        except _OutOfTime:
            pass
        finally:  # what was read before an error or the time limit is worth keeping
            if complete:
                self.history["synced_at"] = _stamp(started)
                self.history["synced_from"] = _stamp(self.since)
            _save_history(self.data_dir, self.history)
        return {"complete": complete, "history": self.history}


def sync_history(
    data_dir: Path,
    since: datetime,
    *,
    client: Optional[LovableClient] = None,
    budget: Optional[float] = None,
    force: bool = False,
) -> bool:
    """Bring the stored history up to date from ``since``. True when nothing is left to read."""
    with _SYNC_LOCK:
        since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        history = load_history(data_dir)
        synced_at, synced_from = parse_time(history.get("synced_at")), parse_time(history.get("synced_from"))
        if not force and synced_at is not None and synced_from is not None:
            age = (datetime.now(timezone.utc) - synced_at).total_seconds()
            if 0 <= age < FRESH_SECONDS and synced_from <= since:
                return True
        return _Sync(data_dir, since, client or LovableClient(data_dir), budget).run()["complete"]
