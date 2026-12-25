"""A small client for remote MCP servers over HTTPS: call one tool, get its JSON.

Only what a read-only source needs (streamable HTTP transport: ``initialize``,
then ``tools/call``). Gittan's own MCP *server* is something else.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Iterator, Optional
from urllib.error import HTTPError
from urllib.request import Request

from core.cli_options import package_version
from core.http_security import build_https_opener

PROTOCOL_VERSION = "2025-06-18"
USER_AGENT = f"timelog-extract/{package_version()}"
MAX_ANSWER_BYTES = 64 * 1024 * 1024


class McpError(RuntimeError):
    """The server refused the call or answered something else than expected."""


class McpRefused(McpError):
    """The server answered, and said no to this particular call."""


class McpUnauthorized(McpError):
    """The access token is missing, expired or revoked."""


def _sse_messages(raw: str) -> Iterator[Any]:
    """The JSON messages inside a ``text/event-stream`` body."""
    data: list[str] = []
    for line in [*raw.splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            try:
                yield json.loads("\n".join(data))
            except ValueError:
                pass
            data = []


class McpHttpClient:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        open_url: Optional[Callable[..., Any]] = None,
        timeout: float = 30.0,
    ) -> None:
        if not url.lower().startswith("https://"):
            raise ValueError("a token is only sent over https")
        self._url = url
        self._token = token
        self._open = open_url or build_https_opener("MCP").open
        self.timeout = timeout
        self._session: Optional[str] = None
        self._ready = False
        self._next_id = 0

    def _post(self, message: Dict[str, Any]) -> Any:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": USER_AGENT,
        }
        if self._ready:
            headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        request = Request(self._url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._open(request, timeout=self.timeout) as resp:
                self._session = resp.headers.get("Mcp-Session-Id") or self._session
                content_type = (resp.headers.get("Content-Type") or "").lower()
                body = resp.read(MAX_ANSWER_BYTES + 1)
        except HTTPError as exc:
            if exc.code == 401:
                raise McpUnauthorized("the sign-in is no longer valid") from exc
            raise McpError(f"HTTP {exc.code}") from exc
        except OSError as exc:  # URLError and timeouts included
            raise McpError(f"no answer ({getattr(exc, 'reason', None) or exc})") from exc
        if len(body) > MAX_ANSWER_BYTES:
            raise McpError("the answer is too large")
        if "id" not in message:
            return None
        text = body.decode("utf-8", "replace")
        if "text/event-stream" in content_type:
            candidates: Any = _sse_messages(text)
        else:
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise McpError("the answer is not JSON") from exc
            candidates = parsed if isinstance(parsed, list) else [parsed]
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("id") == message["id"]:
                if "error" in candidate:
                    error = candidate["error"]
                    detail = error.get("message") if isinstance(error, dict) else error
                    raise McpRefused(str(detail)[:200])
                return candidate.get("result")
        raise McpError("no answer to the request")

    def _request(self, method: str, params: Dict[str, Any]) -> Any:
        self._next_id += 1
        return self._post({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})

    def _connect(self) -> None:
        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "gittan", "version": package_version()},
            },
        )
        self._ready = True
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """The tool's JSON answer (an object)."""
        if not self._ready:
            self._connect()
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise McpError(f"{name}: unexpected answer")
        texts = [
            str(block.get("text", ""))
            for block in result.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        if result.get("isError"):
            raise McpRefused(f"{name}: {' '.join(texts)[:200] or 'failed'}")
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        for text in texts:
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
        raise McpError(f"{name}: the answer holds no JSON object")
