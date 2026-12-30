"""Gittan's own key store for Jira, Toggl and cloud agents: ``~/.gittan/integrations.json``.

Like ``nocfo.json`` (core/nocfo_store.py): hive's Inställningar saves keys here
through ``gittan serve``, so a person never has to export environment variables
in the terminal that runs serve. File mode 0600, written atomically, never read
through a symbolic link. Flags and environment variables still win; this store
is the fallback the collectors read after them.

The bridge never returns a secret: status answers say only which fields are
stored, plus non-secret values (Jira site, email, Toggl workspace id).
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Optional

STORE_NAME = "integrations.json"
STORE_DISPLAY = "~/.gittan/integrations.json"

TOKEN_RE = re.compile(r"[\x21-\x7e]{8,512}")
TOKEN_ERROR = "The API key looks wrong: paste it without spaces (8–512 characters)."
_EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")
_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:\d{1,5})?(/[\x21-\x7e]*)?")
_WORKSPACE_RE = re.compile(r"\d{1,15}")

#: service -> field -> (validator, error text, secret?)
FIELDS: dict[str, dict[str, tuple[re.Pattern, str, bool]]] = {
    "jira": {
        "base_url": (_URL_RE, "The Jira address must start with https://, e.g. https://yourteam.atlassian.net.", False),
        "email": (_EMAIL_RE, "The Jira email looks wrong.", False),
        "api_token": (TOKEN_RE, TOKEN_ERROR, True),
    },
    "toggl": {
        "api_token": (TOKEN_RE, TOKEN_ERROR, True),
        "workspace_id": (_WORKSPACE_RE, "The Toggl workspace id is a number.", False),
    },
    # One key covers Cursor's and Grok Build's cloud agents (core/cloud_agents.py).
    "cursor": {"api_token": (TOKEN_RE, TOKEN_ERROR, True)},
    "slack": {"api_token": (TOKEN_RE, TOKEN_ERROR, True)},
}

#: Request body names (camelCase, like the NoCFO route) -> store fields.
_BODY_NAMES = {"baseUrl": "base_url", "email": "email", "apiToken": "api_token", "workspaceId": "workspace_id"}


class StoreError(ValueError):
    """A value the store refuses; the message never echoes the value."""


def store_path(data_dir: Optional[Path] = None) -> Optional[Path]:
    if data_dir is not None:
        return Path(data_dir) / STORE_NAME
    try:
        from core.config import gittan_data_dir

        return gittan_data_dir() / STORE_NAME
    except Exception:
        return None


def read_private_json(path: Path, display: str) -> tuple[dict, Optional[str]]:
    """(contents, warning). A key file we must not trust reads as empty with a warning."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, f"{display} could not be read: {exc.strerror or exc}"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return {}, f"{display} is not a regular file"
    if st.st_mode & 0o077:
        return {}, f"{display} is readable by others; run chmod 600 on it"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return {}, f"{display} belongs to another user"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, f"{display} is not valid JSON"
    if not isinstance(data, dict):
        return {}, f"{display} is not a JSON object"
    return data, None


def _load(path: Path) -> tuple[dict, Optional[str]]:
    """The stored fields per service, and why nothing was read if so."""
    data, warning = read_private_json(path, STORE_DISPLAY)
    out: dict = {}
    for service, fields in FIELDS.items():
        raw = data.get(service)
        if not isinstance(raw, dict):
            continue
        kept = {k: str(v).strip() for k, v in raw.items() if k in fields and isinstance(v, (str, int))}
        kept = {k: v for k, v in kept.items() if fields[k][0].fullmatch(v)}
        if kept:
            out[service] = kept
    return out, warning


def stored_value(service: str, field: str, data_dir: Optional[Path] = None) -> str:
    """The stored value, or "" (also when the store is missing or untrusted)."""
    path = store_path(data_dir)
    if path is None:
        return ""
    data, _warning = _load(path)
    return str(data.get(service, {}).get(field, ""))


def write_private_json(path: Path, payload: dict, display: str) -> None:
    """Write atomically with mode 0600; refuses to follow a symbolic link."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise StoreError(f"{display} is a symbolic link; remove it first.")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".json", dir=str(path.parent))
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


def save(path: Path, service: str, values: dict[str, str]) -> None:
    """Store the given fields for one service; fields not given keep their value."""
    fields = FIELDS[service]
    current, warning = _load(path)
    if warning and (path.exists() or path.is_symlink()):
        # Never replace a store we refused to read: that would drop the other service's keys.
        raise StoreError(f"{warning}.")
    entry = dict(current.get(service, {}))
    for name, value in values.items():
        pattern, error, _secret = fields[name]
        value = value.strip()
        if name == "base_url":
            value = value.rstrip("/")
        if not pattern.fullmatch(value):
            raise StoreError(error)
        entry[name] = value
    current[service] = entry
    write_private_json(path, current, STORE_DISPLAY)


def clear(path: Path, service: str) -> None:
    current, warning = _load(path)
    if warning and (path.exists() or path.is_symlink()):
        raise StoreError(f"{warning}.")
    if service not in current:
        return
    del current[service]
    if current:
        write_private_json(path, current, STORE_DISPLAY)
    else:
        path.unlink(missing_ok=True)


def _env_name(service: str, field: str) -> str:
    return f"{service.upper()}_{field.upper()}"


def status(path: Optional[Path]) -> dict[str, Any]:
    """What hive may show per service: never a secret."""
    stored, warning = _load(path) if path is not None else ({}, None)
    out: dict[str, Any] = {"storePath": STORE_DISPLAY, "warning": warning}
    for service, fields in FIELDS.items():
        entry = stored.get(service, {})
        info: dict[str, Any] = {"stored": sorted(entry), "fromEnv": []}
        for field, (_p, _e, secret) in fields.items():
            env_names = [_env_name(service, field)]
            if service == "slack" and field == "api_token":
                env_names.append("SLACK_USER_TOKEN")
            if any((os.environ.get(name) or "").strip() for name in env_names):
                info["fromEnv"].append(field)
            if not secret and field in entry:
                info[field] = entry[field]
        have = set(entry) | set(info["fromEnv"])
        info["configured"] = set(fields) <= have
        info["missing"] = sorted(set(fields) - have)
        out[service] = info
    return out


def handle_integration_keys(
    body: dict,
    *,
    data_dir: Optional[Path],
    lock: Lock,
    on_saved: Callable[[], None] = lambda: None,
) -> tuple[int, dict]:
    """Bridge route ``integration-keys``: action show | set | clear, service jira | toggl | cursor | slack."""
    path = store_path(data_dir)
    if path is None:
        return 200, {"ok": False, "data": None, "output": "Gittan's data folder could not be found."}
    action = body.get("action")
    if action == "show":
        return 200, {"ok": True, "data": status(path)}
    service = body.get("service")
    if service not in FIELDS:
        return 400, {"error": "service must be jira, toggl, cursor or slack"}
    try:
        if action == "set":
            values: dict[str, str] = {}
            for body_name, field in _BODY_NAMES.items():
                if body_name not in body or body[body_name] in (None, ""):
                    continue
                if field not in FIELDS[service]:
                    return 400, {"error": f"{body_name} does not apply to {service}"}
                value = body[body_name]
                if isinstance(value, int) and not isinstance(value, bool):
                    value = str(value)
                if not isinstance(value, str):
                    return 400, {"error": f"{body_name} must be a string"}
                values[field] = value
            if not values:
                return 400, {"error": "give at least one value to save"}
            with lock:
                save(path, service, values)
        elif action == "clear":
            with lock:
                clear(path, service)
        else:
            return 400, {"error": "action must be show, set or clear"}
    except StoreError as exc:
        return 400, {"error": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save the keys: {exc.strerror or exc}"}
    on_saved()
    return 200, {"ok": True, "data": status(path)}
