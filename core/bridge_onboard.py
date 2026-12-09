"""``/__gittan/onboard`` for `gittan serve`: the first-run guide in the web view.

``{"action": "status"}`` runs ``gittan onboard --json``: projects config,
customers, whether any project is billable yet, and local GitHub clones that
could become a project (``"repos": false`` skips that scan).

``{"action": "apply", "customer": ..., "project": ..., "hourlyRate": 95,
"repos": [...], "terms": [...], "dryRun": false}`` runs ``gittan onboard
--customer …`` to create the first customer and the project that bills to it.
Everything stays on this machine; both files get a backup before a save.
"""

from __future__ import annotations

import json
import math
import re
import threading
from typing import Callable, Optional

from core.bridge_reported import BadRequest

MAX_ITEMS = 40


def _text(value: object, label: str, *, limit: int = 120) -> str:
    if not isinstance(value, str) or re.search(r"[\0\r\n\t]", value):
        raise BadRequest(f"{label} must be text")
    text = " ".join(value.split())
    if not text or len(text) > limit or text.startswith("-"):
        raise BadRequest(f"{label} must be 1-{limit} characters and not start with '-'")
    return text


def _texts(value: object, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise BadRequest(f"{label} must be a list of at most {MAX_ITEMS} values")
    return [_text(v, label, limit=200) for v in value]


def _rate(value: object) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadRequest("hourlyRate must be a number")
    if not (math.isfinite(value) and 0 < value < 100_000 and round(value, 2) == value):
        raise BadRequest("hourlyRate must be above 0 and below 100000, with at most 2 decimals")
    return f"{float(value):.2f}"


def status_args(body: dict) -> list[str]:
    return ["onboard", "--json", *(["--no-repos"] if body.get("repos") is False else [])]


def apply_args(body: dict) -> list[str]:
    customer = _text(body.get("customer"), "customer")
    project = body.get("project")
    rate = _rate(body.get("hourlyRate"))
    dry_run = False
    if "dryRun" in body:
        if not isinstance(body["dryRun"], bool):
            raise BadRequest("dryRun must be a boolean")
        dry_run = body["dryRun"]
    return [
        "onboard",
        "--json",
        "--customer",
        customer,
        *(["--project", _text(project, "project")] if project not in (None, "") else []),
        *(["--hourly-rate", rate] if rate else []),
        *[a for r in _texts(body.get("repos"), "repos") for a in ("--repo", r)],
        *[a for t in _texts(body.get("terms"), "terms") for a in ("--term", t)],
        *(["--dry-run"] if dry_run else []),
    ]


def handle_onboard(
    body: dict,
    *,
    runner: Callable[[list[str]], tuple[bool, str]],
    projects_config: str,
    lock: threading.Lock,
    on_saved: Optional[Callable[[], None]] = None,
) -> tuple[int, dict]:
    action = body.get("action")
    try:
        if action == "status":
            args = status_args(body)
        elif action == "apply":
            args = apply_args(body)
        else:
            raise BadRequest("action must be status or apply")
    except BadRequest as exc:
        return 400, {"error": str(exc)}
    args = [args[0], "--config", projects_config, *args[1:]]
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
    if good and action == "apply" and "--dry-run" not in args and data.get("changed") and on_saved:
        on_saved()
    return 200, {"ok": good, "data": data, "output": "" if good else output[-500:]}
