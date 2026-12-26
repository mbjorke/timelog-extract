"""The person's Cursor and Grok Build cloud agents, kept in ``~/.gittan/cloud-agents/history.json``.

A cloud agent runs on the provider's machine, so nothing about it is written on
this computer. Cursor's app became Grok Build in November 2026, and both use the
same Cloud Agents API with the same key:
https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints

Agents that a program starts, such as a set of reviewers for each pull request,
look the same in the API. They are told apart by starting seconds after one
another, and kept apart: seen per project (core/bridge_automations.py), never
part of the person's hours.

Stored per agent: its short name, repository and when each run was started. A
run starts when the person sends a prompt, so its start is the time they were
there. The API does not send prompts in these lists, and the one text it can
send along, a run's final answer, is never kept.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional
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
#: A request takes about a second, and each agent needs one or two.
PARALLEL_READS = 6
#: This many agents, each started within this long of the one before, are a program's work.
BATCH_SIZE = 3
BATCH_GAP_SECONDS = 20
#: A run this soon after its agent was made is the one that started it.
FIRST_RUN_SECONDS = 60
#: The whole list is slow to page through, so in between only its new part is asked
#: for. A follow-up to an agent further down the list is found this much later at most.
FULL_LIST_SECONDS = 6 * 3600

KEY_REJECTED = "The Cursor/Grok key was not accepted. Create a new one and save it again."
NO_PLAN = "Cloud agents need a paid Cursor or Grok Build plan."

#: What is stored about each run, by the run's id.
_RUN_PARTS = ("runs", "worked", "run_repos")

_SYNC_LOCK = threading.Lock()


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
    """Prompts counted, automatic runs kept apart, and whether some are still unread."""
    history = load_history(data_dir)
    prompts = [len(own_runs(agent)) for agent in history["agents"].values()]
    unread = history.get("unread")
    return {
        "agents": sum(1 for count in prompts if count),
        "runs": sum(prompts),
        "automatic": sum(len(automatic_runs(agent)) for agent in history["agents"].values()),
        "unread": unread if isinstance(unread, int) else 0,
    }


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
    def __init__(
        self, data_dir: Path, since: datetime, client: CloudAgentsClient, budget: Optional[float], whole_list: bool = False
    ) -> None:
        self.data_dir = data_dir
        self.since = since
        self.client = client
        self.deadline = None if budget is None else time.monotonic() + budget
        self.history = load_history(data_dir)
        self.whole_list = whole_list
        self.stopped = False
        self.read: set = set()
        self.halfway: set = set()
        self.known: Dict[str, Dict[str, Any]] = {
            agent_id: {"id": agent_id, "createdAt": agent.get("created_at")}
            for agent_id, agent in self.history["agents"].items()
        }
        self.batched: set = set()

    def get(self, path: str, **query: Any) -> Dict[str, Any]:
        if self.stopped or (self.deadline is not None and time.monotonic() > self.deadline):
            raise _OutOfTime
        return self.client.get(path, **query)

    def pages(self, path: str, cursor: str = "", **query: Any):
        """(where the page starts, its rows, where the next one starts) for each page."""
        seen = {cursor}
        while True:
            answer = self.get(path, limit=PAGE_SIZE, cursor=cursor, **query)
            following = str(answer.get("nextCursor") or "")
            following = "" if following in seen else following
            yield cursor, _items(answer), following
            if not following:
                return
            seen.add(following)
            cursor = following

    def _needs_reading(self, agent: Dict[str, Any], row: Dict[str, Any]) -> bool:
        updated = parse_time(row.get("updatedAt")) or parse_time(row.get("createdAt"))
        if updated is None or updated < self.since:
            return False
        covered = parse_time(agent.get("runs_from"))
        return agent.get("read_at") != _version(row) or covered is None or covered > self.since

    def _repos(self, path: str, row: Dict[str, Any], pushed: List[List[str]]) -> List[str]:
        # The list or a pushed branch usually names the repository, which saves a request.
        if isinstance(row.get("repos"), list):
            return _slugs(repo.get("url") for repo in row["repos"] if isinstance(repo, dict))
        if found := list(dict.fromkeys(slug for slugs in pushed for slug in slugs)):
            return found
        repos = self.get(path).get("repos")
        return _slugs(repo.get("url") for repo in repos if isinstance(repo, dict)) if isinstance(repos, list) else []

    def _read_runs(self, agent: Dict[str, Any], path: str, cursor: str, part: Dict[str, Dict[str, Any]]) -> None:
        """Runs from ``cursor`` until they meet the stored ones.

        Kept aside under ``runs_left`` until they do: half an agent would look complete.
        """
        covered = parse_time(agent.get("runs_from"))
        # Everything since the last reading is needed, or a gap would look like no work.
        known = [ts for at in (agent.get("runs") or {}).values() if (ts := parse_time(at)) is not None]
        back_to = max(known) if covered and known and covered <= self.since else self.since
        for _start, page, following in self.pages(f"{path}/runs", cursor):
            times = []
            for run in page:
                started = parse_time(run.get("createdAt"))
                if started is not None:
                    times.append(started)
                    part["runs"][str(run["id"])] = _stamp(started)
                    if slugs := _run_repos(run):
                        part["run_repos"][str(run["id"])] = slugs
                    if (seconds := _worked_seconds(run, started)) is not None:
                        part["worked"][str(run["id"])] = seconds
            if times and min(times) <= back_to:
                break
            if following:
                agent["runs_left"] = {"cursor": following, **part}
        agent.pop("runs_left", None)
        for name, values in part.items():
            agent[name] = {**(agent.get(name) or {}), **values}
        agent["runs_from"] = _stamp(min(self.since, covered) if covered else self.since)

    def _read_agent(self, row: Dict[str, Any], agent: Dict[str, Any]) -> Dict[str, Any]:
        """Bring ``agent`` up to date with the service."""
        path = f"/v1/agents/{quote(str(row['id']), safe='')}"
        # A reading that was cut short is finished first, so that the newest runs meet it.
        if left := agent.get("runs_left"):
            try:
                self._read_runs(agent, path, left["cursor"], {name: dict(left[name]) for name in _RUN_PARTS})
            except CloudAgentsError as exc:
                if not _place_is_gone(exc):
                    raise
                agent.pop("runs_left", None)
        self._read_runs(agent, path, "", {name: {} for name in _RUN_PARTS})
        if "repos" not in agent:
            agent["repos"] = self._repos(path, row, list(agent["run_repos"].values()))
        agent["name"] = " ".join(str(row.get("name") or "").split())[:120]
        agent["read_at"] = _version(row)
        agent["created_at"] = str(row.get("createdAt") or "")
        return agent

    def _read_agents(self, rows: List[Dict[str, Any]]) -> None:
        failed: Optional[Exception] = None
        with ThreadPoolExecutor(max_workers=PARALLEL_READS) as pool:
            agents = {str(row["id"]): dict(self.history["agents"].get(str(row["id"])) or {}) for row in rows}
            waiting = {pool.submit(self._read_agent, row, agents[str(row["id"])]): str(row["id"]) for row in rows}
            for done in as_completed(waiting):
                try:
                    self.history["agents"][waiting[done]] = done.result()
                    self.read.add(waiting[done])
                except (_OutOfTime, CloudAgentsError) as exc:
                    failed = failed or exc
                    if "runs_left" in agents[waiting[done]]:
                        self.history["agents"][waiting[done]] = agents[waiting[done]]
                        self.halfway.add(waiting[done])
                    # The rest give up by themselves at their next request. Cancelling
                    # them instead would leave as_completed waiting for ever.
                    self.stopped = True
        if failed is not None:
            raise failed

    def _listed_to(self) -> Optional[datetime]:
        """Agents made after this are all that is asked for, or None for the whole list."""
        listed_at, listed_from = (parse_time(self.history.get(k)) for k in ("listed_at", "listed_from"))
        if self.whole_list or self.history.get("unread") or listed_at is None or listed_from is None or listed_from > self.since:
            return None
        age = (datetime.now(timezone.utc) - listed_at).total_seconds()
        return listed_at if 0 <= age < FULL_LIST_SECONDS else None

    def _list_left(self) -> Optional[Dict[str, str]]:
        """Where an earlier walk through the list was cut short, when it is of use now."""
        left = self.history.get("list_left")
        if self.whole_list or not isinstance(left, dict) or not left.get("cursor"):
            return None
        read_from, newest = parse_time(left.get("from")), parse_time(left.get("newest"))
        return left if read_from is not None and newest is not None and read_from <= self.since else None

    def _read_list(self, cursor: str, listed_to: Optional[datetime], left: Dict[str, str]) -> bool:
        """Read the list from ``cursor``. True when it was read to its end.

        Newest first. Each page is read before the next is asked for, so that a
        report that runs out of time still has something to show for it. ``left``
        is kept with the place that was reached, and tells the next report where to go on.
        """
        for start, page, following in self.pages("/v1/agents", cursor, includeArchived="true"):
            if listed_to is None:
                left["cursor"] = start
            self.known.update((str(row["id"]), row) for row in page)
            self.batched = started_in_batches(list(self.known.values()))
            agents = self.history["agents"]
            wanted = [row for row in page if self._needs_reading(agents.get(str(row["id"])) or {}, row)]
            # The person's own agents first, in case the time runs out.
            wanted.sort(key=lambda row: str(row["id"]) in self.batched)
            unread = len(wanted)
            before = len(self.read)
            try:
                self._read_agents(wanted)
                if listed_to is None and following:
                    left["cursor"] = following
            finally:
                unread -= len(self.read) - before
                self._save(max(1, unread), list_left=left or None)
            made = [ts for row in page if (ts := parse_time(row.get("createdAt"))) is not None]
            if listed_to is not None and made and min(made) < listed_to:
                return False
        return True

    def run(self) -> bool:
        now = _stamp(datetime.now(timezone.utc))
        stamps = {"synced_at": now, "synced_from": _stamp(self.since)}
        left, listed_to = self._list_left(), self._listed_to()
        try:
            if left is not None:
                # What is new since comes first, then the rest of the list.
                left = {**left, "from": _stamp(self.since)}
                whole_list = self._read_list("", parse_time(left["newest"]), left)
                if not whole_list:
                    left["newest"] = now
                    try:
                        whole_list = self._read_list(left["cursor"], None, left)
                    except CloudAgentsError as exc:
                        if _place_is_gone(exc):
                            self._save(1, list_left=None)
                        raise
            else:
                left = {"started": now, "newest": now, "from": _stamp(self.since)} if listed_to is None else {}
                whole_list = self._read_list("", listed_to, left)
        except _OutOfTime:
            return False
        if whole_list:
            stamps.update(listed_at=str(left.get("started") or now), listed_from=_stamp(self.since))
        self._save(0, list_left=None, **stamps)
        return True

    def _save(self, unread: int, **stamps: Any) -> None:
        """Keep what is read so far. A report in another process may have saved meanwhile."""
        stored = load_history(self.data_dir)
        for agent_id in self.read | self.halfway:
            stored["agents"][agent_id] = self.history["agents"][agent_id]
        for agent_id, agent in stored["agents"].items():
            if agent_id in self.known:
                agent["batch"] = agent_id in self.batched
                agent["created_at"] = str(self.known[agent_id].get("createdAt") or "")
        stored.update(stamps, unread=unread)
        if stored.get("list_left") is None:
            stored.pop("list_left", None)
        self.history = stored
        write_private_json(history_path(self.data_dir), stored, STORE_DISPLAY)


def _place_is_gone(exc: CloudAgentsError) -> bool:
    """The service no longer knows the page a reading was to go on from."""
    return exc.http_status in (400, 404, 410, 422)


def _run_repos(run: Dict[str, Any]) -> List[str]:
    """Repositories this run pushed a branch to."""
    git = run.get("git")
    branches = git.get("branches") if isinstance(git, dict) else None
    return _slugs(b.get("repoUrl") for b in branches or [] if isinstance(b, dict))


def _slugs(urls: Iterable[Any]) -> List[str]:
    return list(dict.fromkeys(slug for slug in map(repo_slug, urls) if slug))


def started_in_batches(rows: List[Dict[str, Any]]) -> set:
    """Ids of agents a program started: several, seconds apart, such as reviewers of a pull request.

    The API does not say who or what started an agent, but a person does not
    write three different prompts within seconds of each other.
    """
    times = sorted((ts, str(row["id"])) for row in rows if (ts := parse_time(row.get("createdAt"))) is not None)
    found: set = set()
    group: List[tuple] = []
    for entry in [*times, None]:
        if entry is not None and group and (entry[0] - group[-1][0]).total_seconds() <= BATCH_GAP_SECONDS:
            group.append(entry)
            continue
        if len(group) >= BATCH_SIZE:
            found.update(agent_id for _ts, agent_id in group)
        group = [entry] if entry is not None else []
    return found


def _worked_seconds(run: Dict[str, Any], started: datetime) -> Optional[int]:
    """How long the agent worked on a finished run."""
    if run.get("status") not in ("FINISHED", "ERROR", "CANCELLED", "EXPIRED"):
        return None
    duration = run.get("durationMs")
    if isinstance(duration, (int, float)) and duration >= 0:
        return round(duration / 1000)
    ended = parse_time(run.get("updatedAt"))
    return max(0, round((ended - started).total_seconds())) if ended else None


class Run(NamedTuple):
    started: datetime
    seconds: Optional[int]  # that the agent worked, None while unknown
    repos: List[str]


def _runs(agent: Dict[str, Any], *, automatic: bool) -> List[Run]:
    runs = agent.get("runs")
    worked, run_repos = (v if isinstance(v := agent.get(k), dict) else {} for k in ("worked", "run_repos"))
    created = parse_time(agent.get("created_at"))
    found = []
    for run_id, at in (runs if isinstance(runs, dict) else {}).items():
        started = parse_time(at)
        if started is None:
            continue
        # In a batch the start is a program's; what follows is the person's.
        first = created is not None and (started - created).total_seconds() <= FIRST_RUN_SECONDS
        if (bool(agent.get("batch")) and first) == automatic:
            seconds = worked.get(run_id)
            repos = [str(repo) for repo in run_repos.get(run_id) or agent.get("repos") or []]
            found.append(Run(started, seconds if isinstance(seconds, int) else None, repos))
    return sorted(found, key=lambda run: run.started)


def own_runs(agent: Dict[str, Any]) -> List[Run]:
    """The runs that began with a prompt from the person."""
    return _runs(agent, automatic=False)


def automatic_runs(agent: Dict[str, Any]) -> List[Run]:
    """The runs a program started."""
    return _runs(agent, automatic=True)


def run_project(run: Run, classify: Callable[[str], str]) -> str:
    """The project of the run's repository. An agent can have several: then they must agree.

    Otherwise the run is left without a project, for the person to sort, instead of
    landing on whichever customer's rule happens to fit best.
    """
    # The whole address, so that a project bound to it by URL is found too.
    projects = {classify(f"https://github.com/{repo}") for repo in run.repos}
    return projects.pop() if len(projects) == 1 else classify("")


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
    """Bring the stored history up to date from ``since``. True when nothing is left to read.

    ``force`` asks for the whole list of agents, however lately it was asked for.
    """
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
        return _Sync(data_dir, since, client or CloudAgentsClient(api_key(data_dir)), budget, force).run()


def read_in_background(data_dir: Path, on_read: Callable[[], None], days: int = 90) -> threading.Thread:
    """The first reading takes longer than a report can wait, so a newly saved key starts it at once."""

    def read() -> None:
        try:
            sync_history(data_dir, datetime.now(timezone.utc) - timedelta(days=days), force=True)
        except (CloudAgentsError, StoreError, OSError) as exc:
            logging.warning("Cursor/Grok history: %s", exc)
        finally:
            on_read()

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread
