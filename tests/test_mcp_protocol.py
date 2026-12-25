"""`gittan mcp` on the wire: both generations of the protocol, and a stdout nothing else writes to."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.mcp_protocol import McpServer, Tool, ToolError, serve_lines

ROOT = Path(__file__).resolve().parent.parent
MODERN = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}


def _refuse(_args):
    raise ToolError("not like that", candidates=["project-alpha"])


def _crash(_args):
    raise SystemExit(3)


def _server() -> McpServer:
    text = {"text": {"type": "string"}}
    return McpServer(
        name="gittan", version="1", instructions="Ask first.",
        tools=[
            Tool("echo", "Echo", "Says it back.", lambda a: {"said": a["text"]}, text, ("text",)),
            Tool("refuse", "Refuse", "Says no.", _refuse, writes=True),
            Tool("crash", "Crash", "Breaks.", _crash),
        ],
    )


def _ask(method, params=None, message_id=1):
    return _server().handle({"jsonrpc": "2.0", "id": message_id, "method": method, "params": params or {}})


class ProtocolTests(unittest.TestCase):
    def test_handshake_echoes_a_known_version_and_offers_the_newest_for_an_unknown_one(self):
        self.assertEqual(_ask("initialize", {"protocolVersion": "2025-03-26"})["result"]["protocolVersion"], "2025-03-26")
        result = _ask("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")
        self.assertEqual(result["instructions"], "Ask first.")

    def test_stateless_requests_get_the_fields_the_2026_version_requires(self):
        for method in ("server/discover", "tools/list"):
            result = _ask(method, MODERN)["result"]
            self.assertEqual((result["resultType"], result["cacheScope"], result["ttlMs"]), ("complete", "private", 0))
            self.assertEqual(result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "gittan")
        self.assertIn("2026-07-28", _ask("server/discover", MODERN)["result"]["supportedVersions"])
        self.assertNotIn("resultType", _ask("tools/list")["result"])

    def test_unsupported_version_names_the_supported_ones(self):
        error = _ask("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2031-01-01"}})["error"]
        self.assertEqual(error["code"], -32022)
        self.assertEqual(error["data"]["requested"], "2031-01-01")
        self.assertIn("2026-07-28", error["data"]["supported"])

    def test_tools_say_whether_they_write(self):
        tools = {t["name"]: t for t in _ask("tools/list")["result"]["tools"]}
        self.assertTrue(tools["echo"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["refuse"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["echo"]["inputSchema"]["required"], ["text"])

    def test_call_answers_as_text_and_as_data(self):
        result = _ask("tools/call", {"name": "echo", "arguments": {"text": "hyvä"}})["result"]
        self.assertEqual(result["structuredContent"], {"said": "hyvä"})
        self.assertEqual(json.loads(result["content"][0]["text"]), {"said": "hyvä"})
        self.assertFalse(result["isError"])

    def test_a_failed_call_is_an_answer_not_the_end(self):
        for name, args, expect in (
            ("refuse", {}, "not like that"), ("crash", {}, "SystemExit"), ("echo", {}, "missing argument: text"),
            ("echo", {"text": "a", "extra": 1}, "unknown argument: extra"),
        ):
            with self.subTest(name=name, args=args), self.assertNoLogs("core.mcp_protocol") if name != "crash" else self.assertLogs("core.mcp_protocol"):
                result = _ask("tools/call", {"name": name, "arguments": args})["result"]
                self.assertTrue(result["isError"])
                self.assertIn(expect, result["structuredContent"]["error"])

    def test_notifications_and_stray_answers_get_no_reply(self):
        self.assertIsNone(_server().handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(_server().handle({"jsonrpc": "2.0", "id": 4, "result": {}}))

    def test_bad_lines_are_answered_and_the_next_one_still_works(self):
        out = io.BytesIO()
        ping = b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'
        serve_lines(_server(), io.BytesIO(b"{oops\n\n\xff\n[]\n" + ping), out)
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([a.get("error", {}).get("code") for a in answers], [-32700, -32700, -32600, None])
        self.assertEqual(answers[-1], {"jsonrpc": "2.0", "id": 7, "result": {}})


class StdioProcessTests(unittest.TestCase):
    def test_the_real_command_keeps_stdout_to_the_protocol(self):
        """A real report runs in between: collectors may warn, stdout may not carry it."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "timelog_projects.json").write_text(
                json.dumps({"projects": [{"name": "project-alpha", "match_terms": ["alpha"]}]}), encoding="utf-8"
            )
            requests = [
                {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/call", "params": {"name": "gittan_report", "arguments": {"period": "today"}}},
                {"id": 3, "method": "tools/call", "params": {"name": "gittan_list_projects"}},
            ]
            done = subprocess.run(
                [sys.executable, "timelog_extract.py", "mcp"], cwd=ROOT, capture_output=True, text=True, timeout=120,
                input="".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests),
                env={**os.environ, "HOME": tmp, "GITTAN_HOME": tmp},
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([a["id"] for a in answers], [1, 2, 3])
        self.assertFalse(answers[1]["result"]["isError"], answers[1])
        self.assertEqual(answers[2]["result"]["structuredContent"]["projects"][0]["project"], "project-alpha")


if __name__ == "__main__":
    unittest.main()
