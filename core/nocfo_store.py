"""Gittan's own NoCFO key store: ``~/.gittan/nocfo.json``.

Before this, hive told a new user to "set NOCFO_API_TOKEN and NOCFO_BUSINESS in
the terminal that runs gittan serve" and offered no field to type them into
(onboarding UX walk). Inställningar now saves them here through ``gittan serve``.

The file holds ``api_token`` and ``business`` as JSON, mode 0600, written
atomically. ``core.nocfo_client.inspect_nocfo_credentials`` reads it after flags
and environment variables and before nocfo-cli's own store. The token never
leaves this machine through the bridge: status answers say only whether one is
stored and where the one in use comes from.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from threading import Lock
from typing import Callable, Optional

NOCFO_STORE_NAME = "nocfo.json"
NOCFO_STORE_DISPLAY = "~/.gittan/nocfo.json"

_TOKEN_RE = re.compile(r"[\x21-\x7e]{8,512}")  # printable ASCII, no spaces
_BUSINESS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class StoreError(ValueError):
    """A value the store refuses; the message is safe to show (it never echoes the value)."""


def nocfo_store_path(data_dir: Optional[Path] = None) -> Optional[Path]:
    if data_dir is not None:
        return Path(data_dir) / NOCFO_STORE_NAME
    try:
        from core.config import gittan_data_dir

        return gittan_data_dir() / NOCFO_STORE_NAME
    except Exception:  # GittanHomeError and friends: no store rather than a crash
        return None


def _read(path: Path) -> dict:
    from core.nocfo_client import load_nocfo_cli_config

    cfg = load_nocfo_cli_config(path, display=NOCFO_STORE_DISPLAY)
    out: dict = {}
    if cfg.api_token:
        out["api_token"] = cfg.api_token
    if cfg.business:
        out["business"] = cfg.business
    return out


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise StoreError(f"{NOCFO_STORE_DISPLAY} is a symbolic link; remove it first.")
    fd, tmp = tempfile.mkstemp(prefix=".nocfo-", suffix=".json", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_credentials(path: Path, *, api_token: Optional[str] = None, business: Optional[str] = None) -> None:
    """Store the given values; a value left as None keeps what is stored."""
    current: dict = {}
    if path.exists() or path.is_symlink():
        from core.nocfo_client import load_nocfo_cli_config

        cfg = load_nocfo_cli_config(path, display=NOCFO_STORE_DISPLAY)
        if cfg.warning and "invalid api_token" not in cfg.warning:
            # A store we refused to read (wrong mode, bad JSON) must not be replaced
            # by a partial one: that would silently drop the value not being saved.
            # An invalid token alone is fine to overwrite.
            raise StoreError(f"{NOCFO_STORE_DISPLAY} could not be read safely: {cfg.warning}")
        current = _read(path)
    if api_token is not None:
        token = api_token.strip()
        if not _TOKEN_RE.fullmatch(token):
            raise StoreError("The API key looks wrong: paste it without spaces (8–512 characters).")
        current["api_token"] = token
    if business is not None:
        slug = business.strip()
        if not _BUSINESS_RE.fullmatch(slug):
            raise StoreError("The business id may only hold letters, digits, - and _ (at most 64).")
        current["business"] = slug
    _write(path, current)


def clear_credentials(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def credentials_status(path: Optional[Path]) -> dict:
    """What hive may show: never the token, only whether keys are set and where from."""
    from core.nocfo_client import inspect_nocfo_credentials

    status = inspect_nocfo_credentials(gittan_store_path=path)
    stored = _read(path) if path is not None and path.exists() else {}
    business = stored.get("business") or ""
    return {
        "configured": status.credentials is not None,
        "missing": list(status.missing),
        "tokenSource": status.token_source,  # flag | env | gittan | nocfo_cli | None
        "storedToken": bool(stored.get("api_token")),
        "storedBusinessHint": f"…{business[-3:]}" if len(business) > 3 else ("…" if business else ""),
        "warning": status.config_warning,
        "storePath": NOCFO_STORE_DISPLAY,
    }


def handle_nocfo_credentials(
    body: dict,
    *,
    data_dir: Optional[Path],
    lock: Lock,
    on_saved: Callable[[], None] = lambda: None,
) -> tuple[int, dict]:
    """Bridge route ``nocfo-credentials``: action show | set | clear."""
    path = nocfo_store_path(data_dir)
    if path is None:
        return 200, {"ok": False, "data": None, "output": "Gittan's data folder could not be found."}
    action = body.get("action")
    if action == "show":
        return 200, {"ok": True, "data": credentials_status(path)}
    if action == "set":
        token = body.get("apiToken")
        business = body.get("business")
        for name, value in (("apiToken", token), ("business", business)):
            if value is not None and not isinstance(value, str):
                return 400, {"error": f"{name} must be a string"}
        if not (token or business):
            return 400, {"error": "give apiToken, business or both"}
        try:
            with lock:
                save_credentials(path, api_token=token or None, business=business or None)
        except StoreError as exc:
            return 400, {"error": str(exc)}
        except OSError as exc:
            return 200, {"ok": False, "data": None, "output": f"Could not save the keys: {exc.strerror or exc}"}
        on_saved()
        return 200, {"ok": True, "data": credentials_status(path)}
    if action == "clear":
        try:
            with lock:
                clear_credentials(path)
        except OSError as exc:
            return 200, {"ok": False, "data": None, "output": f"Could not remove the keys: {exc.strerror or exc}"}
        on_saved()
        return 200, {"ok": True, "data": credentials_status(path)}
    return 400, {"error": "action must be show, set or clear"}
