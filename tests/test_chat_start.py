"""`gittan chat-start`: the question Claude asks when a chat starts without a known project."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from core.chat_start import chat_start_note
from core.cli import app
from core.intent_store import read_intents, record_intent
from core.mcp_protocol import ToolError
from core.mcp_tools import GittanTools, McpConfig

CONFIG = {"projects": [
    {"name": "alpha-web", "match_terms": ["alpha-web"]},
    {"name": "beta-shop", "match_terms": ["beta-shop", "acme/beta"]},
]}
ROOT = Path(__file__).resolve().parents[1]


class ChatStartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / "timelog_projects.json"
        self.config.write_text(json.dumps(CONFIG), encoding="utf-8")

    def _folder(self, name: str) -> str:
        (self.home / name).mkdir(exist_ok=True)
        return str(self.home / name)

    def _note(self, session="Chat-1", folder="notes", entry="cli", **event):
        event = {"session_id": session, "cwd": self._folder(folder), **event}
        return chat_start_note(
            event, projects_config=self.config, data_dir=self.home, env={"CLAUDE_CODE_ENTRYPOINT": entry}
        )

    def _tools(self):
        return GittanTools(McpConfig(self.config, self.home, lambda _a: (True, "{}"), lambda *_a, **_k: [], session_id="older"))

    def test_asks_once_when_nothing_gives_the_project(self):
        note = self._note()
        self.assertIn("alpha-web; beta-shop", note)
        self.assertIn('["chat-1"]', note)
        self.assertIsNone(self._note())
        self.assertIsNotNone(self._note(session="chat-2"))

    def test_silent_when_the_folder_gives_the_project(self):
        self.assertIsNone(self._note(folder="alpha-web"))

    def test_silent_when_repo_or_branch_gives_the_project(self):
        repo = self._folder("code")
        subprocess.run(["git", "init", "-q", "-b", "feature/alpha-web", repo], check=True)
        self.assertIsNone(self._note(folder="code"))
        subprocess.run(["git", "-C", repo, "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
        self.assertIsNotNone(self._note(folder="code"))
        other = self._folder("code2")
        subprocess.run(["git", "init", "-q", "-b", "main", other], check=True)
        subprocess.run(["git", "-C", other, "remote", "add", "origin", "https://github.com/acme/beta.git"], check=True)
        self.assertIsNone(self._note(folder="code2"))

    def test_silent_when_already_answered_off_or_unattended(self):
        record_intent("chat-1", "alpha-web", path=self.home / "intent-capture.jsonl")
        self.assertIsNone(self._note())
        self.assertIsNone(self._note(session="chat-2", entry="sdk-cli"))
        self.config.write_text(json.dumps({**CONFIG, "ask_about_chats": "off"}), encoding="utf-8")
        self.assertIsNone(self._note(session="chat-2"))
        self.config.unlink()
        self.assertIsNone(self._note(session="chat-2"))
        self.assertFalse((self.home / "asked-chats.jsonl").exists())

    def test_the_answer_goes_to_the_chat_that_was_asked_about(self):
        args = {"project": "alpha-web", "sessions": ["chat-1"], "answer_quote": "alpha"}
        with self.assertRaises(ToolError):
            self._tools().bind_session(args)
        self._note()
        self._tools().bind_session(args)
        saved = read_intents(path=self.home / "intent-capture.jsonl")
        self.assertEqual([(r["key"], r["project"], r["answer_quote"]) for r in saved], [("chat-1", "alpha-web", "alpha")])

    def test_the_command_prints_what_claude_code_reads_and_never_fails(self):
        event = json.dumps({"session_id": "chat-1", "cwd": self._folder("notes")})
        env = {"GITTAN_HOME": str(self.home), "CLAUDE_CODE_ENTRYPOINT": "cli"}
        with patch.dict(os.environ, env):
            args = ["chat-start", "--projects-config", str(self.config)]
            out = json.loads(CliRunner().invoke(app, args, input=event).output)
            self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
            for bad in ("", "no json", "[]", event):
                done = CliRunner().invoke(app, args, input=bad)
                self.assertEqual((done.exit_code, done.output), (0, ""))

    @unittest.skipIf(os.name == "nt", "the hook file is for Mac and Linux")
    def test_the_hook_file_is_silent_with_an_old_or_missing_gittan(self):
        hook = ROOT / "claude-plugin" / "hooks" / "chat-start.sh"
        old = self.home / "bin" / "gittan"
        old.parent.mkdir()
        old.write_text("#!/bin/sh\necho 'No such command' >&2\nexit 2\n", encoding="utf-8")
        old.chmod(0o755)
        for path in (str(old.parent), "/nowhere"):
            done = subprocess.run(
                ["/bin/sh", str(hook)], env={"HOME": str(self.home / "empty"), "PATH": path},
                input="{}", capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
