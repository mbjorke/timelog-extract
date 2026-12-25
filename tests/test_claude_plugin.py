"""The Claude plugin in ``claude-plugin/`` agrees with the Gittan it starts."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.mcp_tools import McpConfig, build_server

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "claude-plugin"
START = PLUGIN / "server" / "start.sh"
# The skill uses these only when the installed Gittan has them.
OPTIONAL_TOOLS = {"gittan_explain_hours", "gittan_preview_rule_change"}


class ClaudePluginTests(unittest.TestCase):
    def test_the_skill_names_only_tools_that_exist(self):
        text = (PLUGIN / "skills" / "hours-to-invoice" / "SKILL.md").read_text(encoding="utf-8")
        named = set(re.findall(r"`(gittan_[a-z_]*[a-z])`", text))
        with tempfile.TemporaryDirectory() as tmp:
            config = McpConfig(Path(tmp) / "p.json", Path(tmp), lambda _args: (True, "{}"), lambda *_a, **_k: [])
            real = set(build_server(config).tools)
        self.assertIn("gittan_reported_confirm", named)
        self.assertEqual(named - real - OPTIONAL_TOOLS, set())

    def test_marketplace_and_manifest_use_the_same_name(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        for entry in market["plugins"]:
            manifest = json.loads((ROOT / entry["source"] / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(entry["name"], manifest["name"])

    def test_no_bin_folder(self):
        # The Claude app and Cowork refuse a plugin that has one.
        self.assertFalse((PLUGIN / "bin").exists())


@unittest.skipIf(sys.platform == "win32", "the start file is for Mac and Linux")
class StartFileTests(unittest.TestCase):
    def _start(self, home: Path, path: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(START)], env={"HOME": str(home), "PATH": path}, capture_output=True, text=True, timeout=30, check=False
        )

    def _program(self, folder: Path, says: str) -> None:
        folder.mkdir(parents=True)
        program = folder / "gittan"
        program.write_text(f'#!/bin/sh\necho "{says} $*"\n', encoding="utf-8")
        program.chmod(0o755)

    def test_finds_gittan_without_the_terminals_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._program(Path(tmp) / ".local" / "bin", "home")
            self.assertEqual(self._start(Path(tmp), "/nowhere").stdout, "home mcp\n")

    def test_the_path_comes_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._program(Path(tmp) / ".local" / "bin", "home")
            self._program(Path(tmp) / "first", "path")
            self.assertEqual(self._start(Path(tmp), str(Path(tmp) / "first")).stdout, "path mcp\n")

    @unittest.skipIf(
        any(os.path.exists(f"{d}/gittan") for d in ("/opt/homebrew/bin", "/usr/local/bin")), "Gittan is installed here"
    )
    def test_says_so_when_gittan_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self._start(Path(tmp), "/nowhere")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("not installed", done.stderr)


if __name__ == "__main__":
    unittest.main()
