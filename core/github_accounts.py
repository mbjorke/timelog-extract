"""GitHub accounts saved from hive: ``~/.gittan/github.json``.

A freelancer often has two logins, their own and one a customer gave them. Each
account here has a login and, optionally, its own token. GitHub lists a user's
private events only when the request is authenticated as that same user, so one
shared ``GITHUB_TOKEN`` can never cover both.

Same rules as the other key stores (core/integration_keys.py): mode 0600,
written atomically, never read through a symbolic link, and the bridge never
answers with a token.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Optional

from core.integration_keys import (
    TOKEN_ERROR,
    TOKEN_RE,
    StoreError,
    read_private_json,
    write_private_json,
)

STORE_NAME = "github.json"
STORE_DISPLAY = "~/.gittan/github.json"
MAX_ACCOUNTS = 20

# GitHub logins are letters, digits and hyphens; managed company accounts end in "_company".
_LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")


def store_path(data_dir: Optional[Path] = None) -> Optional[Path]:
    if data_dir is not None:
        return Path(data_dir) / STORE_NAME
    try:
        from core.config import gittan_data_dir

        return gittan_data_dir() / STORE_NAME
    except Exception:  # no usable data folder: no store rather than a crash
        return None


def _load(path: Path) -> tuple[list[dict], Optional[str]]:
    """(accounts, warning). A file we must not trust reads as empty with a warning."""
    data, warning = read_private_json(path, STORE_DISPLAY)
    raw = data.get("accounts")
    accounts: list[dict] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        login = item.get("login") if isinstance(item, dict) else None
        if not isinstance(login, str) or not _LOGIN_RE.fullmatch(login) or login.casefold() in seen:
            continue
        seen.add(login.casefold())
        account = {"login": login}
        token = item.get("api_token")
        if isinstance(token, str) and TOKEN_RE.fullmatch(token):
            account["api_token"] = token
        accounts.append(account)
    return accounts, warning


def stored_accounts(data_dir: Optional[Path] = None) -> list[dict]:
    """Accounts as ``{"login", "api_token"?}``; empty when the store is missing or untrusted."""
    path = store_path(data_dir)
    return _load(path)[0] if path is not None else []


def stored_token(login: str, data_dir: Optional[Path] = None) -> str:
    """That account's own token, or ""."""
    wanted = login.casefold()
    for account in stored_accounts(data_dir):
        if account["login"].casefold() == wanted:
            return account.get("api_token", "")
    return ""


def env_logins() -> list[str]:
    raw = os.environ.get("GITHUB_USER") or os.environ.get("GITHUB_LOGIN") or ""
    return [part.strip() for part in raw.split(",") if part.strip()]


def _load_for_change(path: Path) -> list[dict]:
    accounts, warning = _load(path)
    if warning:
        # Never replace a store we refused to read: that would drop the other accounts.
        raise StoreError(f"{warning}.")
    return accounts


def save_account(path: Path, login: str, api_token: Optional[str] = None) -> None:
    """Add an account, or change its token; without a token the stored one is kept."""
    login = login.strip().removeprefix("@")
    if not _LOGIN_RE.fullmatch(login):
        raise StoreError("The GitHub user name may only hold letters, digits and hyphens.")
    token = api_token.strip() if api_token is not None else None
    if token is not None and not TOKEN_RE.fullmatch(token):
        raise StoreError(TOKEN_ERROR)
    accounts = _load_for_change(path)
    account = next((a for a in accounts if a["login"].casefold() == login.casefold()), None)
    if account is None:
        if len(accounts) >= MAX_ACCOUNTS:
            raise StoreError(f"At most {MAX_ACCOUNTS} GitHub accounts can be saved.")
        account = {"login": login}
        accounts.append(account)
    if token is not None:
        account["api_token"] = token
    write_private_json(path, {"accounts": accounts}, STORE_DISPLAY)


def remove_account(path: Path, login: str) -> None:
    accounts = _load_for_change(path)
    kept = [a for a in accounts if a["login"].casefold() != login.strip().casefold()]
    if len(kept) == len(accounts):
        return
    if kept:
        write_private_json(path, {"accounts": kept}, STORE_DISPLAY)
    else:
        path.unlink(missing_ok=True)


def status(path: Path) -> dict[str, Any]:
    """What hive may show: logins and whether each has a token, never the token."""
    accounts, warning = _load(path)
    stored = {a["login"].casefold() for a in accounts}
    return {
        "accounts": [
            {"login": a["login"], "hasToken": "api_token" in a, "fromEnv": False} for a in accounts
        ]
        + [{"login": u, "hasToken": False, "fromEnv": True} for u in env_logins() if u.casefold() not in stored],
        "envToken": bool((os.environ.get("GITHUB_TOKEN") or "").strip()),
        "warning": warning,
        "storePath": STORE_DISPLAY,
    }


def handle_github_accounts(
    body: dict,
    *,
    data_dir: Optional[Path],
    lock: Lock,
    on_saved: Callable[[], None] = lambda: None,
) -> tuple[int, dict]:
    """Bridge route ``github-accounts``: action show | set | clear."""
    path = store_path(data_dir)
    if path is None:
        return 200, {"ok": False, "data": None, "output": "Gittan's data folder could not be found."}
    action = body.get("action")
    if action == "show":
        return 200, {"ok": True, "data": status(path)}
    if action not in ("set", "clear"):
        return 400, {"error": "action must be show, set or clear"}
    login = body.get("login")
    token = body.get("apiToken")
    if not isinstance(login, str) or not login.strip():
        return 400, {"error": "login must be a GitHub user name"}
    if token is not None and not isinstance(token, str):
        return 400, {"error": "apiToken must be a string"}
    try:
        with lock:
            if action == "set":
                save_account(path, login, token or None)
            else:
                remove_account(path, login)
    except StoreError as exc:
        return 400, {"error": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save the account: {exc.strerror or exc}"}
    on_saved()
    return 200, {"ok": True, "data": status(path)}
