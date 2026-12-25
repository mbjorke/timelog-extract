"""Sign in to the person's own Lovable account, read-only: ``~/.gittan/lovable.json``.

Lovable has no API key on its Free and Pro plans, but its MCP server
(https://docs.lovable.dev/integrations/lovable-mcp-server) lets a program on the
person's own computer sign in through the browser: OAuth with a loopback address
and a client that registers itself. Gittan asks for the read scopes only, so it
cannot write a prompt, spend credits or publish anything.

The file holds the tokens and which projects count. Same rules as the other key
stores (core/integration_keys.py): mode 0600, atomic, never through a symbolic
link, and no answer or message ever contains a token.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Dict, Optional
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request

from core.http_security import build_https_opener
from core.integration_keys import StoreError, read_private_json, write_private_json
from core.mcp_http_client import USER_AGENT, McpHttpClient, McpUnauthorized

SERVER_URL = "https://mcp.lovable.dev"
SCOPES = "offline projects:read workspaces:read"
STORE_NAME = "lovable.json"
STORE_DISPLAY = "~/.gittan/lovable.json"
CALLBACK_PATH = "/callback"
SIGN_IN_SECONDS = 300
#: Renew a little early, so a token does not run out between two calls.
EXPIRY_MARGIN_SECONDS = 60
RENEWED_ELSEWHERE_SECONDS = 1.0

EXPIRED = "The Lovable sign-in has run out. Connect again."

# Lovable may hand out a new refresh token each time: two renewals at once in
# ``gittan serve`` would leave the stored one unusable.
_REFRESH_LOCK = Lock()


class LovableAuthError(RuntimeError):
    """Signing in failed, or has to be done again. Safe to show."""


def store_path(data_dir: Optional[Path] = None) -> Path:
    if data_dir is None:
        from core.config import gittan_data_dir

        data_dir = gittan_data_dir()
    return Path(data_dir) / STORE_NAME


def load_account(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """The stored account; empty when there is none or the file is not trusted."""
    return read_private_json(store_path(data_dir), STORE_DISPLAY)[0]


def is_connected(data_dir: Optional[Path] = None) -> bool:
    return bool(load_account(data_dir).get("access_token"))


def save_account(account: Dict[str, Any], data_dir: Optional[Path] = None) -> None:
    write_private_json(store_path(data_dir), account, STORE_DISPLAY)


def disconnect(data_dir: Optional[Path] = None) -> bool:
    """Forget the tokens. Which projects count, and the history already read, stay."""
    account = load_account(data_dir)
    path = store_path(data_dir)
    if not account:
        existed = path.exists() or path.is_symlink()
        path.unlink(missing_ok=True)
        return existed
    save_account(_without_tokens(account), data_dir)
    return bool(account.get("access_token"))


def _without_tokens(account: Dict[str, Any]) -> Dict[str, Any]:
    return {key: account[key] for key in ("user_id", "name", "projects") if key in account}


def _run_out(account: Dict[str, Any], data_dir: Optional[Path]) -> LovableAuthError:
    """Remember that the person has to sign in again, so reports and hive keep saying it."""
    current = load_account(data_dir)
    if not current.get("access_token"):
        return _not_connected(current)
    if current["access_token"] == account.get("access_token"):  # not a newer sign-in's
        save_account({**_without_tokens(current), "expired": True}, data_dir)
    return LovableAuthError(EXPIRED)


def _not_connected(account: Dict[str, Any]) -> LovableAuthError:
    return LovableAuthError(EXPIRED if account.get("expired") else "Lovable is not connected.")


def _renewed_elsewhere(account: Dict[str, Any], data_dir: Optional[Path]) -> Optional[Dict[str, Any]]:
    """The stored account when another thread or process renewed it, None when it is unchanged.

    Raises when it was disconnected meanwhile: a report under way must not connect it again.
    """
    current = load_account(data_dir)
    if not current.get("access_token"):
        raise _not_connected(current)
    return current if current["access_token"] != account.get("access_token") else None


def _fetch_json(open_url: Callable[..., Any], request: Request) -> Dict[str, Any]:
    if not request.full_url.lower().startswith("https://"):
        raise LovableAuthError("Lovable answered with an address that is not https.")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    with open_url(request, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _well_known(base: str, name: str) -> str:
    parsed = urlparse(base)
    return f"{parsed.scheme}://{parsed.netloc}/.well-known/{name}{parsed.path.rstrip('/')}"


def discover(open_url: Callable[..., Any]) -> Dict[str, str]:
    """The sign-in addresses, from the server's own metadata."""
    issuer = SERVER_URL
    try:
        resource = _fetch_json(open_url, Request(_well_known(SERVER_URL, "oauth-protected-resource")))
        servers = resource.get("authorization_servers")
        if isinstance(servers, list) and servers:
            issuer = str(servers[0])
    except HTTPError:
        pass  # older servers are their own authorization server
    metadata: Dict[str, Any] = {}
    for url in (
        _well_known(issuer, "oauth-authorization-server"),
        f"{issuer.rstrip('/')}/.well-known/openid-configuration",
    ):
        try:
            metadata = _fetch_json(open_url, Request(url))
            break
        except HTTPError:
            continue
    names = ("authorization_endpoint", "token_endpoint", "registration_endpoint")
    found = {name: str(metadata.get(name) or "") for name in names}
    if not all(value.lower().startswith("https://") for value in found.values()):
        raise LovableAuthError("Lovable's sign-in could not be found. Try again later.")
    return found


def _token_fields(answer: Dict[str, Any], previous_refresh: str = "") -> Dict[str, Any]:
    token = answer.get("access_token")
    if not isinstance(token, str) or not token:
        raise LovableAuthError("Lovable did not give Gittan access. Try connecting again.")
    try:
        lifetime = float(answer.get("expires_in") or 3600)
    except (TypeError, ValueError):
        lifetime = 3600.0
    return {
        "access_token": token,
        "refresh_token": str(answer.get("refresh_token") or previous_refresh),
        "expires_at": time.time() + lifetime,
    }


def _form_request(url: str, fields: Dict[str, str]) -> Request:
    return Request(
        url,
        data=urlencode(fields).encode("ascii"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )


class SignIn:
    """One sign-in: open ``url`` in the browser, then ``finish()`` waits for the answer."""

    def __init__(self, data_dir: Optional[Path] = None, open_url: Optional[Callable[..., Any]] = None) -> None:
        self._data_dir = data_dir
        self._open = open_url or build_https_opener("Lovable").open
        self._answer: Dict[str, str] = {}
        self._state = secrets.token_urlsafe(24)
        self._verifier = secrets.token_urlsafe(48)
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self._server.timeout = 1.0
        self._redirect = f"http://127.0.0.1:{self._server.server_address[1]}{CALLBACK_PATH}"
        try:
            self._endpoints = discover(self._open)
            self._client_id = self._register()
        except LovableAuthError:
            self._server.server_close()
            raise
        except (OSError, ValueError) as exc:
            self._server.server_close()
            raise LovableAuthError(f"Lovable did not answer ({getattr(exc, 'reason', None) or exc}).") from exc
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self._verifier.encode("ascii")).digest())
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "redirect_uri": self._redirect,
                "scope": SCOPES,
                "state": self._state,
                "code_challenge": challenge.rstrip(b"=").decode("ascii"),
                "code_challenge_method": "S256",
                "resource": SERVER_URL,
            }
        )
        joiner = "&" if "?" in self._endpoints["authorization_endpoint"] else "?"
        self.url = f"{self._endpoints['authorization_endpoint']}{joiner}{query}"

    def _handler(self) -> type:
        sign_in = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, *_args: Any) -> None:  # the address holds the one-time code
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
                # Any page can call a local port. Only the browser that opened
                # our sign-in address knows the state.
                known = secrets.compare_digest(
                    query.get("state", "").encode("utf-8"), sign_in._state.encode("utf-8")
                )
                if parsed.path != CALLBACK_PATH or not known:
                    self.send_error(404)
                    return
                sign_in._answer = query
                ok = "code" in query
                text = (
                    "Gittan can now read your Lovable projects. You can close this tab."
                    if ok
                    else "Lovable was not connected. You can close this tab and try again."
                )
                page = f"<!doctype html><meta charset=utf-8><title>Gittan</title><p>{text}</p>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(page)

        return Handler

    def _register(self) -> str:
        body = {
            "client_name": "Gittan",
            "redirect_uris": [self._redirect],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": SCOPES,
        }
        answer = _fetch_json(
            self._open,
            Request(
                self._endpoints["registration_endpoint"],
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            ),
        )
        client_id = answer.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise LovableAuthError("Lovable did not accept Gittan as an app.")
        return client_id

    def cancel(self) -> None:
        self._server.server_close()

    def finish(self, seconds: float = SIGN_IN_SECONDS) -> Dict[str, Any]:
        """Wait for the browser, store the account and return it."""
        deadline = time.monotonic() + seconds
        try:
            while not self._answer and time.monotonic() < deadline:
                self._server.handle_request()
        finally:
            self._server.server_close()
        if not self._answer:
            raise LovableAuthError("The sign-in was not finished in time. Try again.")
        code = self._answer.get("code")
        if not code:
            raise LovableAuthError("Lovable was not connected: the request was declined.")
        try:
            tokens = _token_fields(
                _fetch_json(
                    self._open,
                    _form_request(
                        self._endpoints["token_endpoint"],
                        {
                            "grant_type": "authorization_code",
                            "code": code,
                            "redirect_uri": self._redirect,
                            "client_id": self._client_id,
                            "code_verifier": self._verifier,
                            "resource": SERVER_URL,
                        },
                    ),
                )
            )
            me = McpHttpClient(SERVER_URL, tokens["access_token"], open_url=self._open).call_tool("get_me", {})
        except (OSError, ValueError) as exc:
            raise LovableAuthError(f"Lovable did not answer ({getattr(exc, 'reason', None) or exc}).") from exc
        # A new sign-in to the same account keeps the choice of projects.
        previous = load_account(self._data_dir)
        user_id = str(me.get("id") or "")
        account = {
            **tokens,
            "client_id": self._client_id,
            "token_endpoint": self._endpoints["token_endpoint"],
            "user_id": user_id,
            "name": str(me.get("name") or ""),
            "projects": previous.get("projects", {}) if previous.get("user_id") == user_id else {},
        }
        try:
            save_account(account, self._data_dir)
        except StoreError as exc:
            raise LovableAuthError(str(exc)) from exc
        return account


def _renewed(account: Dict[str, Any], data_dir: Optional[Path], open_url: Callable[..., Any]) -> Dict[str, Any]:
    with _REFRESH_LOCK:
        if (newer := _renewed_elsewhere(account, data_dir)) is not None:
            return newer
        refresh = str(account.get("refresh_token") or "")
        endpoint = str(account.get("token_endpoint") or "")
        if not refresh or not endpoint:
            raise _run_out(account, data_dir)
        fields = {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": str(account.get("client_id") or ""),
            "resource": SERVER_URL,
        }
        try:
            tokens = _token_fields(_fetch_json(open_url, _form_request(endpoint, fields)), refresh)
        except HTTPError as exc:
            if exc.code in (400, 401, 403):
                # Another gittan process may have used this refresh token a moment ago.
                time.sleep(RENEWED_ELSEWHERE_SECONDS)
                if (newer := _renewed_elsewhere(account, data_dir)) is not None:
                    return newer
                raise _run_out(account, data_dir) from exc
            raise LovableAuthError(f"Lovable did not answer (HTTP {exc.code}).") from exc
        except (OSError, ValueError) as exc:
            raise LovableAuthError(f"Lovable did not answer ({getattr(exc, 'reason', None) or exc}).") from exc
        if (newer := _renewed_elsewhere(account, data_dir)) is not None:
            return newer
        # What is stored now, so a choice of projects made meanwhile is kept.
        renewed = {**load_account(data_dir), **tokens}
        save_account(renewed, data_dir)
        return renewed


class LovableClient:
    """Calls Lovable's read tools with the stored sign-in, renewing it when needed."""

    def __init__(self, data_dir: Optional[Path] = None, open_url: Optional[Callable[..., Any]] = None) -> None:
        self._data_dir = data_dir
        self._open = open_url or build_https_opener("Lovable").open
        self.account = load_account(data_dir)
        if not self.account.get("access_token"):
            raise _not_connected(self.account)
        self._mcp: Optional[McpHttpClient] = None

    def _client(self, *, renew: bool = False) -> McpHttpClient:
        try:
            expires = float(self.account.get("expires_at") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        if renew or time.time() > expires - EXPIRY_MARGIN_SECONDS:
            self.account = _renewed(self.account, self._data_dir, self._open)
            self._mcp = None
        if self._mcp is None:
            self._mcp = McpHttpClient(SERVER_URL, self.account["access_token"], open_url=self._open)
        return self._mcp

    def call(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return self._client().call_tool(tool, arguments)
        except McpUnauthorized:
            pass
        try:
            return self._client(renew=True).call_tool(tool, arguments)
        except McpUnauthorized as exc:
            raise _run_out(self.account, self._data_dir) from exc
