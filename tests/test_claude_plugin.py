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
DIRECTORY = ROOT / "claude-plugin-directory"
START = PLUGIN / "server" / "start.sh"

# Tools the skill leaves out on purpose, and why. A new tool goes here or in the skill.
LEFT_OUT = {
    "gittan_list_projects": "the tools that take a project name already point to it",
    "gittan_sorting_rules": "the weekly routine explains hours and previews a change, it does not list rules",
}


class ClaudePluginTests(unittest.TestCase):
    def _named_and_real(self) -> tuple[set, set]:
        text = (PLUGIN / "skills" / "hours-to-invoice" / "SKILL.md").read_text(encoding="utf-8")
        named = set(re.findall(r"`(gittan_[a-z0-9_]*[a-z0-9])`", text))
        with tempfile.TemporaryDirectory() as tmp:
            config = McpConfig(Path(tmp) / "p.json", Path(tmp), lambda _args: (True, "{}"), lambda *_a, **_k: [])
            real = set(build_server(config).tools)
        return named, real

    def test_the_skill_names_only_tools_that_exist(self):
        named, real = self._named_and_real()
        self.assertIn("gittan_reported_confirm", named)
        self.assertEqual(named - real, set())

    def test_every_tool_is_in_the_skill_or_left_out_on_purpose(self):
        named, real = self._named_and_real()
        self.assertEqual(
            real - named, set(LEFT_OUT), "Name the tool in the skill, or add it to LEFT_OUT with the reason."
        )
        self.assertTrue(all(reason.strip() for reason in LEFT_OUT.values()))

    def test_the_plugin_has_gittans_version(self):
        # Claude Code fetches a new copy of the plugin only when its version changes.
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        version = re.search(r'^version = "([^"]+)"$', project, re.MULTILINE)
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(version)
        self.assertEqual(manifest["version"], version.group(1))

    def test_marketplace_and_manifest_use_the_same_name(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        for entry in market["plugins"]:
            manifest = json.loads((ROOT / entry["source"] / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(entry["name"], manifest["name"])

    def test_no_bin_folder(self):
        # The Claude app and Cowork refuse a plugin that has one.
        self.assertFalse((PLUGIN / "bin").exists())


class DirectoryPluginTests(unittest.TestCase):
    """The variant for Claude's plugin directory, which takes no programs from an unverified publisher."""

    def test_it_holds_only_text_and_the_icon(self):
        files = {str(p.relative_to(DIRECTORY).as_posix()) for p in DIRECTORY.rglob("*") if not p.is_dir()}
        self.assertEqual(
            files,
            {"README.md", ".claude-plugin/plugin.json", ".claude-plugin/icon.png", "skills/hours-to-invoice/SKILL.md"},
        )
        self.assertFalse(any(p.is_symlink() for p in DIRECTORY.rglob("*")))

    def test_same_skill_as_the_full_plugin(self):
        skill = Path("skills") / "hours-to-invoice" / "SKILL.md"
        self.assertEqual(
            (DIRECTORY / skill).read_text(encoding="utf-8"),
            (PLUGIN / skill).read_text(encoding="utf-8"),
            "Copy claude-plugin's SKILL.md to claude-plugin-directory.",
        )

    def test_same_manifest_apart_from_the_description(self):
        full, listed = (
            json.loads((folder / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            for folder in (PLUGIN, DIRECTORY)
        )
        full.pop("description")
        self.assertIn("connected to Claude", listed.pop("description"))
        self.assertEqual(listed, full)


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
        self.assertIn("gittan mcp-setup", done.stderr)


if __name__ == "__main__":
    unittest.main()
