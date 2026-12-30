"""Bridge route ``connection-check``: does a saved key actually work?

Hive used to show a green "key saved" for any text pasted into the field, so a
person found out about a wrong key only when an invoice draft failed. This asks
the service itself, read-only, with the credentials every other command would
use, and answers with one word that hive can turn into advice. The answer never
holds a key, and never repeats what the service wrote.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Optional
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

TIMEOUT_SECONDS = 10.0

OK = "ok"
PUBLIC_ONLY = "public_only"  # GitHub account without a token of its own
REJECTED = "rejected"  # the service says the key is wrong, expired or lacks access
NOT_FOUND = "not_found"  # the key works, but not this business, site, workspace or user
NO_PRIVATE = "no_private_access"  # the key works, but may not read what Gittan needs (GitHub events, Slack search)
OTHER_ACCOUNT = "other_account"  # the token belongs to another GitHub login
UNREACHABLE = "unreachable"  # no answer, or an error on the service's side
MISSING = "missing"
NO_PLAN = "no_plan"  # the key works, but the account's plan has no cloud agents

_NO_ARGS = SimpleNamespace()


def _state_for(http_status: int) -> str:
    if http_status in (401, 403):
        return REJECTED
    return NOT_FOUND if http_status == 404 else UNREACHABLE


def _get(open_url: Callable[..., Any], url: str, headers: Dict[str, str]) -> Any:
    if not url.lower().startswith("https://"):
        raise ValueError("a key is only sent over https")
    with open_url(Request(url, headers={"Accept": "application/json", **headers}), timeout=TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _check_nocfo(data_dir: Optional[Path]) -> Dict[str, Any]:
    from core.nocfo_client import NocfoHttpError, inspect_nocfo_credentials, verify_business_access
    from core.nocfo_store import nocfo_store_path

    creds = inspect_nocfo_credentials(gittan_store_path=nocfo_store_path(data_dir)).credentials
    if creds is None:
        return {"state": MISSING}
    try:
        verify_business_access(creds, timeout=TIMEOUT_SECONDS)
    except NocfoHttpError as exc:
        return {"state": _state_for(exc.status), "httpStatus": exc.status}
    return {"state": OK}


def _check_jira() -> Dict[str, Any]:
    from collectors import jira

    creds = jira.resolve_jira_credentials(_NO_ARGS)
    if creds is None:
        return {"state": MISSING}
    auth = {"Authorization": jira._jira_auth_header(creds.email, creds.api_token)}
    _get(jira.urlopen, f"{creds.base_url}/rest/api/3/myself", auth)
    return {"state": OK}


def _check_toggl() -> Dict[str, Any]:
    from collectors import toggl

    creds = toggl.resolve_toggl_credentials(_NO_ARGS)
    if creds is None:
        return {"state": MISSING}
    auth = {"Authorization": toggl._toggl_auth_header(creds.api_token)}
    _get(toggl.urlopen, f"{toggl.TOGGL_API_BASE}/api/v9/me", auth)
    try:
        _get(toggl.urlopen, f"{toggl.TOGGL_API_BASE}/api/v9/workspaces/{creds.workspace_id}", auth)
    except HTTPError as exc:
        if exc.code in (400, 403, 404):  # the token just worked, so it is the workspace
            return {"state": NOT_FOUND, "httpStatus": exc.code}
        raise
    return {"state": OK}


def _check_cursor(data_dir: Optional[Path]) -> Dict[str, Any]:
    from core import cloud_agents

    key = cloud_agents.api_key(data_dir)
    if not key:
        return {"state": MISSING}
    try:
        cloud_agents.CloudAgentsClient(key).get("/v1/agents", limit=1)
    except cloud_agents.CloudAgentsError as exc:
        if not exc.http_status:
            return {"state": UNREACHABLE}
        state = NO_PLAN if str(exc) == cloud_agents.NO_PLAN else _state_for(exc.http_status)
        return {"state": state, "httpStatus": exc.http_status}
    return {"state": OK}


#: Slack answers HTTP 200 also when it refuses, with one of these words.
_SLACK_REJECTED = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"}
_SLACK_NO_ACCESS = {"missing_scope", "not_allowed_token_type", "no_permission"}  # such as a bot token


def _check_slack(data_dir: Optional[Path]) -> Dict[str, Any]:
    from collectors import slack
    from core.integration_keys import stored_value

    # The saved key is read from the same folder it was written to.
    token = slack.resolve_slack_token(_NO_ARGS) or stored_value("slack", "api_token", data_dir)
    if not token:
        return {"state": MISSING}
    try:
        slack.verify_token(token)
    except slack.SlackApiError as exc:
        if exc.code in _SLACK_REJECTED:
            return {"state": REJECTED}
        return {"state": NO_PRIVATE if exc.code in _SLACK_NO_ACCESS else UNREACHABLE}
    return {"state": OK}


def _check_github(login: str, data_dir: Optional[Path]) -> Dict[str, Any]:
    from collectors import github
    from core.github_accounts import stored_token

    base = github.resolve_github_api_base()
    headers = {"User-Agent": github.USER_AGENT}
    user_url = f"{base}/users/{quote(login, safe='')}"
    own = stored_token(login, data_dir)
    # The same fallback as the collector: a shared GITHUB_TOKEN when the account has none.
    token = own or (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        _get(github.urlopen, user_url, headers)
        return {"state": PUBLIC_ONLY}
    headers["Authorization"] = f"Bearer {token}"
    who = _get(github.urlopen, f"{base}/user", headers)
    actual = str(who.get("login") or "") if isinstance(who, dict) else ""
    if actual.casefold() != login.casefold():
        if not own:  # a shared token is expected to belong to someone else
            _get(github.urlopen, user_url, headers)
            return {"state": PUBLIC_ONLY}
        # GitHub would answer with public events only, without saying so.
        return {"state": OTHER_ACCOUNT, "actualLogin": actual}
    try:
        _get(github.urlopen, f"{user_url}/events?per_page=1", headers)
    except HTTPError as exc:
        if exc.code in (403, 404) and not _is_rate_limited(exc):
            return {"state": NO_PRIVATE, "httpStatus": exc.code}
        raise
    return {"state": OK}


def _is_rate_limited(exc: HTTPError) -> bool:
    return exc.code == 429 or (exc.code == 403 and (exc.headers or {}).get("X-RateLimit-Remaining") == "0")


def handle_connection_check(body: dict, *, data_dir: Optional[Path]) -> tuple[int, dict]:
    service = body.get("service")
    login = body.get("login")
    if service == "github":
        if not isinstance(login, str) or not login.strip():
            return 400, {"error": "login must be a GitHub user name"}
    elif service not in ("nocfo", "jira", "toggl", "cursor", "slack"):
        return 400, {"error": "service must be nocfo, jira, toggl, cursor, slack or github"}
    try:
        if service == "nocfo":
            result = _check_nocfo(data_dir)
        elif service == "jira":
            result = _check_jira()
        elif service == "toggl":
            result = _check_toggl()
        elif service == "cursor":
            result = _check_cursor(data_dir)
        elif service == "slack":
            result = _check_slack(data_dir)
        else:
            result = _check_github(login.strip(), data_dir)
    except HTTPError as exc:
        state = UNREACHABLE if _is_rate_limited(exc) else _state_for(exc.code)
        result = {"state": state, "httpStatus": exc.code}
    except (RuntimeError, OSError, ValueError):  # no network, a timeout, or not the API we expected
        result = {"state": UNREACHABLE}
    return 200, {"ok": True, "data": {"service": service, **result}}
