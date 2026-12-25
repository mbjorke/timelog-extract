"""Bridge routes ``toggl-projects`` and ``toggl-add``: put missing work into Toggl.

Hive shows the work Gittan found that has no time entry in Toggl. Here the person
adds the rows they ticked, at the hours they happened, and can take them back.

What must not happen is the same hour twice, since people invoice from Toggl. So
Toggl is read again right before anything is written, and a row is left out when a
timer already covers it: a second click, a retry after a lost answer or a timer
fixed in Toggl meanwhile adds nothing. Each entry goes into the local operation log
(``core/toggl_oplog.py``) as soon as it exists, so it can be undone here or with
``gittan toggl-sync --rollback``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from time import sleep
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError

from collectors import toggl
from core import bridge_toggl_entries as reading
from core.bridge_reported import BadRequest
from core.config import (
    backup_projects_config_if_exists,
    load_projects_config_payload,
    save_projects_config_payload,
)
from core.connection_check import _get
from core.toggl_oplog import new_op_id, record_push, rows_for_op
from core.toggl_sync import GITTAN_TAG, build_project_id_map, rollback_op

MAX_ITEMS = 40
MAX_DESCRIPTION = 500
# Toggl asks for about one request a second.
PACE_SECONDS = 1.0
# A timer stopped a few seconds into the next one is not the same work.
OVERLAP_SECONDS = 60
PROJECTS_PER_PAGE = 200
MAX_PROJECT_PAGES = 5

_FAILURES = (HTTPError, RuntimeError, OSError, ValueError, HTTPException)
_WRITING = Lock()


def _fail(code: str, **more: Any) -> Dict[str, Any]:
    return {"ok": False, "data": {"code": code, **more}}


def _why(exc: BaseException) -> Dict[str, Any]:
    """A failed request as ``code`` plus what hive needs to explain it."""
    http = exc if isinstance(exc, HTTPError) else exc.__cause__
    if not isinstance(http, HTTPError):
        return {"code": "unreachable"}
    if http.code in (402, 429):
        return {"code": "quota", "retryAfterSeconds": int(reading._seconds_until_reset(http))}
    if http.code == 401:
        return {"code": "rejected"}
    # The key works for reading, so it is this workspace or project that is wrong or gone.
    return {"code": "refused" if http.code in (400, 403, 404) else "unreachable", "httpStatus": http.code}


def _credentials() -> Any:
    """Credentials, or the answer that says what is missing."""
    args = SimpleNamespace()
    if not toggl.resolve_toggl_api_token(args):
        return _fail("missing_credentials")
    return toggl.resolve_toggl_credentials(args) or _fail("missing_workspace")


def toggl_projects(projects_config: Path) -> Dict[str, Any]:
    """The Toggl projects a person can log on, and which Gittan projects are already linked."""
    creds = _credentials()
    if isinstance(creds, dict):
        return creds
    auth = {"Authorization": toggl._toggl_auth_header(creds.api_token)}
    found: List[Dict[str, Any]] = []
    try:
        for page in range(1, MAX_PROJECT_PAGES + 1):
            url = (
                f"{toggl.TOGGL_API_BASE}/api/v9/workspaces/{creds.workspace_id}/projects"
                f"?active=true&per_page={PROJECTS_PER_PAGE}&page={page}"
            )
            listed = _get(toggl.urlopen, url, auth) or []
            if not isinstance(listed, list):
                raise ValueError("not a list of projects")
            found += [p for p in listed if isinstance(p, dict)]
            if len(listed) < PROJECTS_PER_PAGE:
                break
    except _FAILURES as exc:
        return {"ok": False, "data": _why(exc)}
    try:
        linked = build_project_id_map(load_projects_config_payload(projects_config).get("projects", []))
    except (OSError, ValueError):
        linked = {}
    projects = {
        p["id"]: {"id": p["id"], "name": str(p.get("name") or f"#{p['id']}"), "client": str(p.get("client_name") or "")}
        for p in found
        if isinstance(p.get("id"), int) and not isinstance(p.get("id"), bool)
    }
    return {
        "ok": True,
        "data": {"code": "ok", "projects": sorted(projects.values(), key=lambda p: (p["client"].lower(), p["name"].lower())), "linked": linked},
    }


def _moment(value: Any, name: str) -> datetime:
    """The person's own clock back to a moment: the reverse of ``reading._wall``, same offset."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            raise ValueError
        return parsed.replace(microsecond=0, tzinfo=datetime.now().astimezone().tzinfo)
    except (TypeError, ValueError):
        raise BadRequest(f"{name} must be a local time like 2026-12-14T09:00:00") from None


def _whole(value: Any, name: str, most: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= most:
        raise BadRequest(f"{name} must be a whole number from 1 to {most}")
    return value


def _item(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise BadRequest("each item must be an object")
    start, end = _moment(raw.get("start"), "start"), _moment(raw.get("end"), "end")
    if not timedelta(0) <= end - start <= timedelta(days=1):
        raise BadRequest("end must be within a day after start")
    project, description = raw.get("project"), raw.get("description")
    if not isinstance(project, str) or not isinstance(description, str):
        raise BadRequest("project and description must be text")
    return {
        "project": project,
        "togglProjectId": _whole(raw.get("togglProjectId"), "togglProjectId", 2**53),
        "start": start,
        "end": end,
        "seconds": _whole(raw.get("seconds"), "seconds", 24 * 3600),
        "description": " ".join(description.split())[:MAX_DESCRIPTION],
    }


def _already_there(item: Dict[str, Any], entries: List[Dict[str, Any]], now: datetime) -> bool:
    # A trace of a minute is written with its least billable length: both spans must be free.
    item_end = max(item["end"], item["start"] + timedelta(seconds=item["seconds"]))
    for raw in entries:
        start, duration = reading._instant(raw.get("start")), raw.get("duration")
        if raw.get("server_deleted_at") or start is None or not isinstance(duration, (int, float)):
            continue
        tags = [t for t in raw.get("tags") or [] if isinstance(t, str)]
        if any(t.startswith(f"{GITTAN_TAG}:") for t in tags):
            continue  # a day's sum from `gittan toggl-sync`, at a made-up hour
        if GITTAN_TAG in tags and start == item["start"]:
            return True  # the same row again, also when it is too short to overlap
        end = now if duration < 0 else start + timedelta(seconds=duration)
        shared = min(end, item_end) - max(start, item["start"])
        if shared.total_seconds() > OVERLAP_SECONDS or shared == item_end - item["start"]:
            return True
    return False


def _save_links(projects_config: Path, links: Dict[str, int]) -> None:
    """Remember which Toggl project each Gittan project goes to. Nothing else in the file changes."""
    try:
        payload = load_projects_config_payload(projects_config)
        changed = False
        for profile in payload.get("projects", []):
            wanted = links.get(str(profile.get("name") or "").strip()) if isinstance(profile, dict) else None
            if wanted and profile.get("toggl_project_id") != wanted:
                profile["toggl_project_id"] = wanted
                changed = True
        if changed:
            backup_projects_config_if_exists(projects_config)
            save_projects_config_payload(projects_config, payload)
    except (OSError, ValueError) as exc:
        # The time is in Toggl; next time the person picks the project again.
        logging.warning("Could not save the Toggl project link: %s", exc)


def _add(body: dict, projects_config: Path, config_lock: Any) -> Dict[str, Any]:
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not 0 < len(raw_items) <= MAX_ITEMS:
        raise BadRequest(f"items must be a list of 1 to {MAX_ITEMS}")
    items = [_item(raw) for raw in raw_items]
    first = min(i["start"] for i in items).date().isoformat()
    last = max(i["end"] for i in items).date().isoformat()
    reading._window({"from": first, "to": last})
    creds = _credentials()
    if isinstance(creds, dict):
        return creds
    with _WRITING:
        try:
            present = reading.fetch_days(creds.api_token, first, last)
        except reading.TooOld as exc:
            return exc.answer()
        except _FAILURES as exc:
            return {"ok": False, "data": _why(exc)}
        op_id, added, skipped = new_op_id(), [], []
        undoable = False
        stopped: Optional[Dict[str, Any]] = None
        for index, item in enumerate(items):
            if _already_there(item, present, datetime.now(timezone.utc)):
                skipped.append(index)
                continue
            if added:
                sleep(PACE_SECONDS)
            sent = (creds, item["start"], item["seconds"], item["description"], item["togglProjectId"], [GITTAN_TAG])
            try:
                entry_id = toggl.post_toggl_time_entry(*sent)
            except _FAILURES as exc:
                stopped = _why(exc)
                break
            day = item["start"].date().isoformat()
            try:
                record_push(
                    op_id=op_id,
                    workspace_id=creds.workspace_id,
                    entry_id=entry_id,
                    project_id=item["togglProjectId"],
                    day=day,
                    marker_tag=f"{GITTAN_TAG}:{item['togglProjectId']}:{day}",
                    payload=toggl.build_time_entry_payload(*sent),
                )
            except OSError as exc:
                # An entry that cannot be undone is not left behind.
                logging.warning("Toggl op-log write failed for entry %s: %s", entry_id, exc)
                stopped = {"code": "log_failed"}
                try:
                    toggl.delete_toggl_time_entry(creds, entry_id)
                except _FAILURES as left:
                    logging.warning("Toggl entry %s could not be removed either: %s", entry_id, left)
                    stopped = {"code": "not_undoable"}
                    added.append(index)
                break
            added.append(index)
            undoable = True
            # The next row must not land on this one either.
            present.append({"start": item["start"].isoformat(), "duration": item["seconds"], "tags": [GITTAN_TAG]})
        reading.forget_toggl_entries()
    if added:
        with config_lock:
            _save_links(projects_config, {items[i]["project"]: items[i]["togglProjectId"] for i in added})
    if stopped and not added:
        return {"ok": False, "data": stopped}
    return {
        "ok": True,
        "data": {"code": "ok", "opId": op_id if undoable else None, "added": added, "skipped": skipped, "stopped": stopped},
    }


def _undo(body: dict) -> Dict[str, Any]:
    op_id = body.get("opId")
    if not isinstance(op_id, str) or not rows_for_op(op_id):
        raise BadRequest("unknown opId")
    creds = _credentials()
    if isinstance(creds, dict):
        return creds
    last: List[BaseException] = []

    def delete(creds: Any, entry_id: str, workspace_id: int) -> str:
        if last:  # Toggl said no: asking for the rest only burns the hour's requests
            raise RuntimeError("stopped after an earlier failure")
        try:
            status = toggl.delete_toggl_time_entry(creds, entry_id, workspace_id)
        except _FAILURES as exc:
            last.append(exc)
            raise
        sleep(PACE_SECONDS)
        return status

    with _WRITING:
        result = rollback_op(creds, op_id, delete_fn=delete)
        reading.forget_toggl_entries()
    if result.failed:
        return {"ok": False, "data": {**_why(last[0]), "left": result.failed}}
    return {"ok": True, "data": {"code": "ok", "removed": result.deleted + result.gone + result.already}}


def handle_toggl_add(body: dict, projects_config: Path, config_lock: Any) -> Dict[str, Any]:
    """``{"action": "add", "items": [...]}`` or ``{"action": "undo", "opId": "..."}``."""
    action = body.get("action")
    if action == "add":
        return _add(body, projects_config, config_lock)
    if action == "undo":
        return _undo(body)
    raise BadRequest("action must be add or undo")
