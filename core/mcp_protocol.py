"""The Model Context Protocol over stdio, as much of it as Gittan needs: tools.

Written against the standard library on purpose. The official SDK brings a web
server, a crypto library and compiled wheels into every ``pip install`` for what
is, over stdio, one JSON object per line and four methods.

Two generations of clients are in use, and both are answered:

- up to ``2025-11-25``: an ``initialize`` handshake, then requests.
- ``2026-07-28``: no handshake. ``server/discover`` is optional and each request
  names its protocol version in ``params._meta``.

stdout belongs to the protocol. :func:`serve_stdio` moves everything else that
prints (a collector's warning, a child process) to stderr, because one stray
line there ends the conversation.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable, Dict, List, Optional

_LOGGER = logging.getLogger(__name__)

HANDSHAKE_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
STATELESS_VERSIONS = ("2026-07-28",)
_META = "io.modelcontextprotocol/"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
UNSUPPORTED_VERSION = -32022


class ToolError(Exception):
    """A tool could not do what was asked. The message is for the assistant to act on."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    run: Callable[[Dict[str, Any]], Dict[str, Any]]
    properties: Dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    writes: bool = False

    def describe(self) -> Dict[str, Any]:
        schema: Dict[str, Any] = {
            "type": "object",
            "properties": self.properties,
            "additionalProperties": False,
        }
        if self.required:
            schema["required"] = list(self.required)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": not self.writes,
                # Every store is append-only: a wrong answer costs one more record.
                "destructiveHint": False,
                "openWorldHint": False,
            },
        }


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.data = code, data


class McpServer:
    """Answers one JSON-RPC message at a time. No I/O here, so tests call it directly."""

    def __init__(self, *, name: str, version: str, instructions: str, tools: List[Tool]) -> None:
        self.info = {"name": name, "version": version}
        self.instructions = instructions
        self.tools = {tool.name: tool for tool in tools}

    def handle(self, message: Any) -> Any:
        """The answer to one message, or ``None`` when it needs none."""
        if isinstance(message, list):  # batches: only in 2025-03-26, harmless to accept
            if not message:
                return _error(None, INVALID_REQUEST, "empty batch")
            answers = [a for a in (self.handle(m) for m in message) if a is not None]
            return answers or None
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "a message must be a JSON object")
        if not isinstance(message.get("method"), str):
            # An answer to a request; Gittan sends none, so there is nothing to match it to.
            return None if "result" in message or "error" in message else _error(
                message.get("id"), INVALID_REQUEST, "method is missing"
            )
        if message.get("id") is None:
            return None  # a notification
        params = message.get("params")
        try:
            if params is not None and not isinstance(params, dict):
                raise _RpcError(INVALID_PARAMS, "params must be an object")
            result = self._dispatch(message["method"], params or {})
        except _RpcError as exc:
            return _error(message["id"], exc.code, str(exc), exc.data)
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    def _dispatch(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in HANDSHAKE_VERSIONS else HANDSHAKE_VERSIONS[-1],
                "capabilities": {"tools": {}},
                "serverInfo": self.info,
                "instructions": self.instructions,
            }
        if method == "ping":
            return {}
        stateless = self._is_stateless(params)
        if method == "server/discover":
            result: Dict[str, Any] = {
                "supportedVersions": [*STATELESS_VERSIONS, *reversed(HANDSHAKE_VERSIONS)],
                "capabilities": {"tools": {}},
                "instructions": self.instructions,
            }
            return self._stamp(result, cacheable=True)
        if method == "tools/list":
            result = {"tools": [tool.describe() for tool in self.tools.values()]}
            return self._stamp(result, cacheable=True) if stateless else result
        if method == "tools/call":
            result = self._call(params)
            return self._stamp(result) if stateless else result
        raise _RpcError(METHOD_NOT_FOUND, f"unknown method {method}")

    @staticmethod
    def _is_stateless(params: Dict[str, Any]) -> bool:
        meta = params.get("_meta")
        version = meta.get(_META + "protocolVersion") if isinstance(meta, dict) else None
        if version is None:
            return False
        supported = [*STATELESS_VERSIONS, *HANDSHAKE_VERSIONS]
        if version not in supported:
            raise _RpcError(
                UNSUPPORTED_VERSION,
                f"unsupported protocol version {version}",
                {"supported": supported, "requested": str(version)},
            )
        return version in STATELESS_VERSIONS

    def _stamp(self, result: Dict[str, Any], *, cacheable: bool = False) -> Dict[str, Any]:
        out = {**result, "resultType": "complete", "_meta": {_META + "serverInfo": self.info}}
        if cacheable:
            out.update(ttlMs=0, cacheScope="private")
        return out

    def _call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        tool = self.tools.get(str(params.get("name")))
        if tool is None:
            raise _RpcError(INVALID_PARAMS, f"unknown tool {params.get('name')!r}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _RpcError(INVALID_PARAMS, "arguments must be an object")
        try:
            unknown = sorted(set(arguments) - set(tool.properties))
            if unknown:
                raise ToolError(f"unknown argument: {', '.join(unknown)}")
            missing = [name for name in tool.required if arguments.get(name) is None]
            if missing:
                raise ToolError(f"missing argument: {', '.join(missing)}")
            return _tool_result(tool.run(arguments))
        except ToolError as exc:
            return _tool_result({"error": str(exc), **exc.details}, is_error=True)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - one failed call must not end the chat
            _LOGGER.exception("%s failed", tool.name)
            return _tool_result({"error": f"Gittan failed: {type(exc).__name__}: {exc}"}, is_error=True)


def _tool_result(payload: Dict[str, Any], *, is_error: bool = False) -> Dict[str, Any]:
    # Older clients read only the text, newer ones the structured copy.
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def _error(message_id: Any, code: int, text: str, data: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": code, "message": text}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


def serve_lines(server: McpServer, reader: BinaryIO, writer: BinaryIO) -> None:
    """Answer newline-delimited JSON until the client closes the stream."""
    for raw in iter(reader.readline, b""):
        if not raw.strip():
            continue
        answer: Optional[Any]
        try:
            message = json.loads(raw.decode("utf-8"))
        except ValueError:  # bad UTF-8 is one too
            answer = _error(None, PARSE_ERROR, "not valid JSON")
        else:
            answer = server.handle(message)
        if answer is not None:
            writer.write(json.dumps(answer).encode("ascii") + b"\n")
            writer.flush()


def serve_stdio(server: McpServer) -> None:
    """Serve on this process's stdin and stdout, and keep both to the protocol alone."""
    reader = os.fdopen(os.dup(0), "rb")
    writer = os.fdopen(os.dup(1), "wb")
    # Children inherit 0 and 1: they must neither eat a request nor print into an answer.
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        serve_lines(server, reader, writer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass  # the client went away
