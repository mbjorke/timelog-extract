"""Bridge route ``lovable-account``: connect a Lovable account from hive.

``connect`` answers with the address to open and then waits for the browser in
the background; hive asks ``show`` until ``connecting`` is false. No answer
holds a token.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core import lovable_account, lovable_history
from core.integration_keys import StoreError
from core.mcp_http_client import McpError

FIRST_READ_DAYS = 90


class _Pending:
    """The one sign-in that can be waiting at a time, and how the last one ended."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sign_in: Optional[lovable_account.SignIn] = None
        self.reading = False
        self.error = ""


_PENDING = _Pending()


def project_rows(data_dir: Optional[Path]) -> List[Dict[str, Any]]:
    account = lovable_account.load_account(data_dir)
    folder = lovable_account.store_path(data_dir).parent
    rows = [
        {
            "id": project_id,
            "name": str(project.get("name") or ""),
            "workspace": str(project.get("workspace") or ""),
            "owned": bool(project.get("owned")),
            "counts": lovable_history.project_counts(project_id, project, account),
            "prompts": len(project.get("prompts") or {}),
            "editedAt": str(project.get("edited_at") or ""),
        }
        for project_id, project in lovable_history.load_history(folder)["projects"].items()
    ]
    return sorted(rows, key=lambda row: row["editedAt"], reverse=True)


def status(data_dir: Optional[Path]) -> Dict[str, Any]:
    account = lovable_account.load_account(data_dir)
    connected = bool(account.get("access_token"))
    return {
        "connected": connected,
        "name": str(account.get("name") or "") if connected else "",
        "expired": bool(account.get("expired")),
        "connecting": _PENDING.sign_in is not None,
        "reading": _PENDING.reading,
        "error": _PENDING.error,
        "projects": project_rows(data_dir) if connected else [],
        "storePath": lovable_account.STORE_DISPLAY,
    }


def _read_history(data_dir: Optional[Path], on_changed: Callable[[], None]) -> None:
    folder = lovable_account.store_path(data_dir).parent
    _PENDING.reading, _PENDING.error = True, ""
    try:
        since = datetime.now(timezone.utc) - timedelta(days=FIRST_READ_DAYS)
        lovable_history.sync_history(folder, since, force=True)
    except (lovable_account.LovableAuthError, McpError, OSError, ValueError) as exc:
        logging.warning("Lovable history: %s", exc)
        _PENDING.error = str(exc)
    finally:
        _PENDING.reading = False
        on_changed()


def _wait_for_browser(
    sign_in: lovable_account.SignIn, data_dir: Optional[Path], on_changed: Callable[[], None]
) -> None:
    try:
        sign_in.finish()
        _PENDING.reading = True  # before the sign-in counts as over, so hive keeps asking
    except (lovable_account.LovableAuthError, McpError, OSError, ValueError) as exc:
        _PENDING.error = str(exc)
        return
    finally:
        _PENDING.sign_in = None
    _read_history(data_dir, on_changed)


def _start(target: Callable[..., None], *args: Any) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()


def _connect(data_dir: Optional[Path], on_changed: Callable[[], None]) -> tuple[int, dict]:
    with _PENDING.lock:
        waiting = _PENDING.sign_in
        if waiting is None:
            _PENDING.error = ""
            try:
                waiting = lovable_account.SignIn(data_dir)
            except (lovable_account.LovableAuthError, OSError) as exc:
                return 200, {"ok": False, "data": None, "output": str(exc)}
            _PENDING.sign_in = waiting
            _start(_wait_for_browser, waiting, data_dir, on_changed)
    return 200, {"ok": True, "data": {**status(data_dir), "url": waiting.url}}


def handle_lovable_account(
    body: dict,
    *,
    data_dir: Optional[Path],
    lock: Any,
    on_changed: Callable[[], None] = lambda: None,
) -> tuple[int, dict]:
    """``{"action": "show" | "connect" | "clear"}`` or ``{"action": "count", "project": id, "counts": bool}``."""
    action = body.get("action")
    if action == "show":
        return 200, {"ok": True, "data": status(data_dir)}
    if action == "connect":
        return _connect(data_dir, on_changed)
    if action not in ("clear", "count"):
        return 400, {"error": "action must be show, connect, count or clear"}
    try:
        if action == "clear":
            with lock:
                lovable_account.disconnect(data_dir)
            _PENDING.error = ""
            on_changed()
            return 200, {"ok": True, "data": status(data_dir)}
        project, counts = body.get("project"), body.get("counts")
        if not isinstance(project, str) or not isinstance(counts, bool):
            return 400, {"error": "count needs project (an id) and counts (true or false)"}
        if project not in {row["id"] for row in project_rows(data_dir)}:
            return 400, {"error": "unknown Lovable project"}
        with lock:
            lovable_history.set_project_counts(project, counts, data_dir)
    except StoreError as exc:
        return 400, {"error": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save: {exc.strerror or exc}"}
    on_changed()
    if counts:
        _PENDING.reading = True  # before the answer, so hive knows to wait
        _start(_read_history, data_dir, on_changed)
    return 200, {"ok": True, "data": status(data_dir)}
