"""The person's Cursor and Grok Build cloud agents, kept in ``~/.gittan/cloud-agents/history.json``.

A cloud agent runs on the provider's machine, so nothing about it is written on
this computer. Cursor's app became Grok Build in November 2026, and both use the
same Cloud Agents API with the same key:
https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints

Stored per agent: its short name, repository and when each run was started. A
run starts when the person sends a prompt, so its start is the time they were
there. The API does not send prompts in these lists, and the one text it can
send along, a run's final answer, is never kept.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request

from core.cli_options import package_version
from core.http_security import build_https_opener
from core.integration_keys import StoreError, read_private_json, stored_value, write_private_json

API_BASE = "https://api.cursor.com"
SERVICE = "cursor"
KEY_PAGE = "https://grok.com/dashboard/api-keys"
DIR_NAME = "cloud-agents"
FILE_NAME = "history.json"
STORE_DISPLAY = "~/.gittan/cloud-agents/history.json"
PAGE_SIZE = 100
TIMEOUT_SECONDS = 15.0
MAX_ANSWER_BYTES = 16 * 1024 * 1024
#: A report asks at most this often; in between it reads the file.
FRESH_SECONDS = 600
#: How long one report may wait. The rest is read the next time.
REPORT_BUDGET_SECONDS = 20.0

KEY_REJECTED = "The Cursor/Grok key was not accepted. Create a new one and save it again."
NO_PLAN = "Cloud agents need a paid Cursor or Grok Build plan."

_SYNC_LOCK = Lock()


class CloudAgentsError(RuntimeError):
    """The service refused or did not answer as expected. Safe to show."""

    def __init__(self, message: str, http_status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class _OutOfTime(Exception):
    pass


def history_path(data_dir: Path) -> Path:
    return Path(data_dir) / DIR_NAME / FILE_NAME


def api_key(data_dir: Optional[Path] = None) -> str:
    import os

    return (os.environ.get("CURSOR_API_TOKEN") or "").strip() or stored_value(SERVICE, "api_token", data_dir)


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


def repo_slug(url: Any) -> str:
    """``owner/name`` from a repository address, or "" when it is not one."""
    text = str(url or "").strip().split("://", 1)[-1].rstrip("/").removesuffix(".git")
    parts = text.split("/")
    return "/".join(parts[1:]) if len(parts) >= 3 and all(parts) else ""


def load_history(data_dir: Path) -> Dict[str, Any]:
    data, _warning = read_private_json(history_path(data_dir), STORE_DISPLAY)
    agents = data.get("agents")
    agents = agents if isinstance(agents, dict) else {}
    data["agents"] = {k: v for k, v in agents.items() if isinstance(v, dict)}
    return data


def history_summary(data_dir: Path) -> Dict[str, int]:
    agents = load_history(data_dir)["agents"].values()
    with_runs = [agent for agent in agents if agent.get("runs")]
    return {"agents": len(with_runs), "runs": sum(len(agent["runs"]) for agent in with_runs)}


class CloudAgentsClient:
    """Read-only: it only ever sends GET requests."""

    def __init__(self, key: str, *, open_url: Optional[Callable[..., Any]] = None) -> None:
        self._key = key
        self._open = open_url or build_https_opener("Cursor/Grok").open

    def get(self, path: str, **query: Any) -> Dict[str, Any]:
        asked = urlencode({k: v for k, v in query.items() if v not in (None, "")})
        request = Request(
            f"{API_BASE}{path}" + (f"?{asked}" if asked else ""),
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self._key}",
                "User-Agent": f"timelog-extract/{package_version()}",
            },
        )
        try:
            with self._open(request, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read(MAX_ANSWER_BYTES + 1)
        except HTTPError as exc:
            raise _refusal(exc) from None
        except (URLError, OSError) as exc:
            raise CloudAgentsError(f"Cursor/Grok could not be reached ({getattr(exc, 'reason', exc)}).") from None
        if len(raw) > MAX_ANSWER_BYTES:
            raise CloudAgentsError("Cursor/Grok sent more than expected.")
        try:
            answer = json.loads(raw.decode("utf-8"))
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise CloudAgentsError("Cursor/Grok answered something unexpected.")
        return answer


def _refusal(exc: HTTPError) -> CloudAgentsError:
    code = ""
    try:
        error = json.loads(exc.read(65536).decode("utf-8")).get("error")
        code = str(error.get("code") or "") if isinstance(error, dict) else ""
    except (OSError, ValueError, AttributeError):
        pass
    if exc.code == 403 and code in ("plan_required", "feature_unavailable"):
        message = NO_PLAN
    elif exc.code in (401, 403):
        message = KEY_REJECTED
    elif exc.code == 429:
        message = "Cursor/Grok asks Gittan to wait a little; the next report continues."
    else:
        message = f"Cursor/Grok answered with an error (HTTP {exc.code})."
    return CloudAgentsError(message, exc.code, code)


def _items(answer: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = answer.get("items")
    if not isinstance(rows, list):
        raise CloudAgentsError("Cursor/Grok answered something unexpected.")
    return [row for row in rows if isinstance(row, dict) and row.get("id")]


class _Sync:
    def __init__(self, data_dir: Path, since: datetime, client: CloudAgentsClient, budget: Optional[float]) -> None:
        self.data_dir = data_dir
        self.since = since
        self.client = client
        self.deadline = None if budget is None else time.monotonic() + budget
        self.history = load_history(data_dir)

    def get(self, path: str, **query: Any) -> Dict[str, Any]:
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise _OutOfTime
        return self.client.get(path, **query)

    def pages(self, path: str, **query: Any):
        cursor, seen = "", set()
        while True:
            answer = self.get(path, limit=PAGE_SIZE, cursor=cursor, **query)
            yield _items(answer)
            cursor = str(answer.get("nextCursor") or "")
            if not cursor or cursor in seen:
                return
            seen.add(cursor)

    def _needs_reading(self, agent: Dict[str, Any], row: Dict[str, Any]) -> bool:
        updated = parse_time(row.get("updatedAt")) or parse_time(row.get("createdAt"))
        if updated is None or updated < self.since:
            return False
        covered = parse_time(agent.get("runs_from"))
        return agent.get("read_at") != _version(row) or covered is None or covered > self.since

    def _read_agent(self, agent_id: str, row: Dict[str, Any]) -> None:
        # Stored only when all of it is read: half an agent would look complete.
        path = f"/v1/agents/{quote(agent_id, safe='')}"
        agent = dict(self.history["agents"].get(agent_id) or {})
        if "repos" not in agent:
            repos = self.get(path).get("repos")
            repos = repos if isinstance(repos, list) else []
            slugs = [repo_slug(repo.get("url")) for repo in repos if isinstance(repo, dict)]
            agent["repos"] = [slug for slug in slugs if slug]
        runs = dict(agent.get("runs") or {})
        for page in self.pages(f"{path}/runs"):
            times = []
            for run in page:
                started = parse_time(run.get("createdAt"))
                if started is not None:
                    times.append(started)
                    runs[str(run["id"])] = _stamp(started)
            if times and min(times) < self.since:
                break
        covered = parse_time(agent.get("runs_from"))
        agent["name"] = " ".join(str(row.get("name") or "").split())[:120]
        agent["runs"] = runs
        agent["runs_from"] = _stamp(min(self.since, covered) if covered else self.since)
        agent["read_at"] = _version(row)
        self.history["agents"][agent_id] = agent

    def run(self) -> bool:
        started = datetime.now(timezone.utc)
        complete = False
        try:
            # An old agent can have a new run, so the whole list is looked through.
            for page in self.pages("/v1/agents", includeArchived="true"):
                for row in page:
                    agent_id = str(row["id"])
                    if self._needs_reading(self.history["agents"].get(agent_id) or {}, row):
                        self._read_agent(agent_id, row)
            complete = True
        except _OutOfTime:
            pass
        finally:  # what was read before an error or the time limit is worth keeping
            if complete:
                self.history["synced_at"] = _stamp(started)
                self.history["synced_from"] = _stamp(self.since)
            write_private_json(history_path(self.data_dir), self.history, STORE_DISPLAY)
        return complete


def _version(row: Dict[str, Any]) -> str:
    return f"{row.get('updatedAt') or ''} {row.get('latestRunId') or ''}"


def sync_history(
    data_dir: Path,
    since: datetime,
    *,
    client: Optional[CloudAgentsClient] = None,
    budget: Optional[float] = None,
    force: bool = False,
) -> bool:
    """Bring the stored history up to date from ``since``. True when nothing is left to read."""
    with _SYNC_LOCK:
        since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        _data, warning = read_private_json(history_path(data_dir), STORE_DISPLAY)
        if warning:
            raise StoreError(f"{warning}.")
        history = load_history(data_dir)
        synced_at, synced_from = parse_time(history.get("synced_at")), parse_time(history.get("synced_from"))
        if not force and synced_at is not None and synced_from is not None:
            age = (datetime.now(timezone.utc) - synced_at).total_seconds()
            if 0 <= age < FRESH_SECONDS and synced_from <= since:
                return True
        return _Sync(data_dir, since, client or CloudAgentsClient(api_key(data_dir)), budget).run()
