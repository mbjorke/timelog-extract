"""``/__gittan/unmapped`` for `gittan serve`: sources no project claims yet.

``{"action": "show"}`` runs ``gittan review --json`` (URL hosts from browser
evidence plus new GitHub remotes) and answers with its JSON. A review runs a
full report, so the answer is kept in memory for a few minutes; any save
through this route empties that memory.

``{"action": "apply", "project": ..., "urlKeys": [...], "repos": [...]}`` runs
``gittan review-apply`` to link the chosen sources to one project, optionally
creating it (``"create": true``, ``"customer"``) or only previewing
(``"dryRun": true``). Everything stays on this machine.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Callable, Optional

from core.bridge_reported import BadRequest

CACHE_SECONDS = 600
MAX_SOURCES = 50
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")

_cache: dict[tuple[str, ...], tuple[float, dict]] = {}
_cache_lock = threading.Lock()
# Bumped on every clear: a review that started before a save must not refill the memory.
_generation = 0


def clear_cache() -> None:
    global _generation
    with _cache_lock:
        _cache.clear()
        _generation += 1


def _current_generation() -> int:
    with _cache_lock:
        return _generation


def _value(value: object, label: str) -> str:
    if not isinstance(value, str) or re.search(r"[\0\r\n\t]", value):
        raise BadRequest(f"{label} must be text")
    text = value.strip()
    if not text or len(text) > 200 or text.startswith("-"):
        raise BadRequest(f"{label} must be 1-200 characters and not start with '-'")
    return text


def _values(value: object, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_SOURCES:
        raise BadRequest(f"{label} must be a list of at most {MAX_SOURCES} values")
    return [_value(v, label) for v in value]


def show_args(body: dict) -> list[str]:
    start, end = body.get("from"), body.get("to")
    if start is None and end is None:
        return ["review", "--json"]  # review's own default window: the last 7 days
    for label, value in (("from", start), ("to", end)):
        if not isinstance(value, str) or not DAY.fullmatch(value):
            raise BadRequest(f"{label} must be YYYY-MM-DD")
    if start > end:
        raise BadRequest("from must be on or before to")
    return ["review", "--json", "--from", start, "--to", end]


def apply_args(body: dict) -> list[str]:
    project = _value(body.get("project"), "project")
    keys = _values(body.get("urlKeys"), "urlKeys")
    repos = _values(body.get("repos"), "repos")
    if not keys and not repos:
        raise BadRequest("nothing to link: pass urlKeys or repos")
    create = body.get("create") is True
    customer = body.get("customer")
    if customer is not None and not create:
        raise BadRequest("customer only applies when creating a project")
    return [
        "review-apply",
        "--json",
        *[a for k in keys for a in ("--url-key", k)],
        *[a for r in repos for a in ("--repo", r)],
        *(["--create"] if create else []),
        *(["--customer", _value(customer, "customer")] if customer is not None else []),
        *(["--dry-run"] if body.get("dryRun") is True else []),
        "--",
        project,
    ]


def handle_unmapped(
    body: dict,
    *,
    runner: Callable[[list[str]], tuple[bool, str]],
    projects_config: str,
    lock: threading.Lock,
    on_saved: Optional[Callable[[], None]] = None,
) -> tuple[int, dict]:
    action = body.get("action")
    try:
        if action == "show":
            args = show_args(body)
        elif action == "apply":
            args = apply_args(body)
        else:
            raise BadRequest("action must be show or apply")
    except BadRequest as exc:
        return 400, {"error": str(exc)}

    flag = "--projects-config" if args[0] == "review" else "--config"
    args = [args[0], flag, projects_config, *args[1:]]
    cache_key = tuple(args)
    if action == "show" and body.get("refresh") is not True:
        with _cache_lock:
            hit = _cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return 200, {**hit[1], "cached": True}

    started = _current_generation()
    if action == "apply":
        with lock:
            ok, output = runner(args)
    else:
        ok, output = runner(args)
    data = None
    if ok:
        try:
            data = json.loads(output)
        except ValueError:
            data = None
    good = ok and isinstance(data, dict)
    answer = {"ok": good, "data": data, "output": "" if good else output[:500]}
    if good and action == "show":
        with _cache_lock:
            if _generation == started:
                _cache[cache_key] = (time.monotonic(), answer)
    if good and action == "apply" and "--dry-run" not in args and data.get("changed"):
        clear_cache()
        if on_saved:
            on_saved()
    return 200, ({**answer, "cached": False} if action == "show" else answer)
