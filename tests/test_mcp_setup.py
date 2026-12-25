"""`gittan mcp-setup` edits another app's settings file: nothing else in it may change."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from core.cli import app
from core.mcp_setup import (
    McpSetupError,
    claude_code_command,
    json_apps,
    secrets_not_copied,
    server_entry,
    write_json_app,
)

ENTRY = {"command": "/opt/bin/gittan", "args": ["mcp"]}


class McpSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cursor = json_apps(self.home)["cursor"]
        self.cursor.config.parent.mkdir()

    def saved(self):
        return json.loads(self.cursor.config.read_text(encoding="utf-8"))

    def test_other_servers_and_settings_survive_and_the_old_file_is_kept(self):
        before = {"theme": "dark", "mcpServers": {"other": {"command": "x"}}}
        self.cursor.config.write_text(json.dumps(before), encoding="utf-8")
        self.cursor.config.chmod(0o640)
        self.assertTrue(write_json_app(self.cursor, ENTRY))
        self.assertEqual(self.saved(), {"theme": "dark", "mcpServers": {"other": {"command": "x"}, "gittan": ENTRY}})
        self.assertEqual(json.loads((self.cursor.config.parent / "mcp.json.before-gittan").read_text()), before)
        self.assertEqual(self.cursor.config.stat().st_mode & 0o777, 0o640)
        self.assertFalse(write_json_app(self.cursor, ENTRY))
        self.assertTrue(write_json_app(self.cursor, None))
        self.assertEqual(self.saved(), before)
        self.assertFalse(write_json_app(self.cursor, None))

    def test_a_new_file_is_made_and_a_link_is_followed(self):
        real = self.home / "dotfiles.json"
        real.write_text("{}", encoding="utf-8")
        self.cursor.config.symlink_to(real)
        write_json_app(self.cursor, ENTRY)
        self.assertTrue(self.cursor.config.is_symlink())
        self.assertIn("gittan", json.loads(real.read_text())["mcpServers"])
        self.cursor.config.unlink()
        write_json_app(self.cursor, ENTRY)
        self.assertEqual(self.saved(), {"mcpServers": {"gittan": ENTRY}})

    def test_a_file_gittan_does_not_understand_is_left_alone(self):
        for text in ("{ // comment\n}", "[]", '{"mcpServers": []}'):
            self.cursor.config.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(McpSetupError):
                write_json_app(self.cursor, ENTRY)
            self.assertEqual(self.cursor.config.read_text(), text)

    def test_an_app_that_is_not_installed_is_not_made_up(self):
        with self.assertRaisesRegex(McpSetupError, "does not seem to be installed"):
            write_json_app(json_apps(self.home)["claude-desktop"], ENTRY)

    def test_paths_per_platform(self):
        mac = json_apps(self.home, platform="darwin")["claude-desktop"].config
        self.assertEqual(mac.relative_to(self.home).as_posix(), "Library/Application Support/Claude/claude_desktop_config.json")
        windows = json_apps(self.home, platform="win32", env={"APPDATA": str(self.home / "roam")})["claude-desktop"].config
        self.assertEqual(windows.relative_to(self.home).as_posix(), "roam/Claude/claude_desktop_config.json")

    def test_the_app_gets_an_absolute_command_and_the_data_folder_in_use(self):
        with patch("core.mcp_setup.shutil.which", return_value="/opt/bin/gittan"):
            entry = server_entry("gittan", env={"GITTAN_HOME": "/data"})
            relative = server_entry("gittan", env={"GITTAN_PROJECTS_CONFIG": "./sandbox/projects.json"})
            shell = {"GITHUB_USER": "someone", "GITHUB_TOKEN": "secret-1", "TOGGL_API_TOKEN": "secret-2"}
            self.assertEqual(server_entry("gittan", env=shell)["env"], {"GITHUB_USER": "someone"})
        self.assertEqual(secrets_not_copied(shell), ["GITHUB_TOKEN", "TOGGL_API_TOKEN"])
        self.assertEqual(entry, {**ENTRY, "env": {"GITTAN_HOME": "/data"}})
        self.assertEqual(relative["env"], {"GITTAN_PROJECTS_CONFIG": str(Path.cwd() / "sandbox" / "projects.json")})
        with patch("core.mcp_setup.shutil.which", return_value=None), patch(
            "core.mcp_setup._importable_anywhere", return_value=False
        ), self.assertRaisesRegex(McpSetupError, "not installed"):
            server_entry("timelog_extract.py", env={})
        with patch("core.mcp_setup.shutil.which", return_value=None), patch(
            "core.mcp_setup._importable_anywhere", return_value=True
        ):
            fallback = server_entry("timelog_extract.py", env={})
        self.assertTrue(Path(fallback["command"]).is_absolute())
        self.assertEqual(fallback["args"], ["-m", "timelog_extract", "mcp"])
        self.assertEqual(
            claude_code_command(entry),
            ["claude", "mcp", "add", "--env", "GITTAN_HOME=/data", "--scope", "user", "gittan", "--", "/opt/bin/gittan", "mcp"],
        )

    def test_the_command(self):
        run = CliRunner().invoke
        with patch("pathlib.Path.home", return_value=self.home), patch(
            "core.mcp_setup.shutil.which", return_value="/opt/bin/gittan"
        ):
            self.assertIn("gittan mcp-setup claude-desktop", run(app, ["mcp-setup"]).output)
            self.assertEqual(run(app, ["mcp-setup", "cursor", "--dry-run"]).exit_code, 0)
            self.assertFalse(self.cursor.config.exists())
            done = run(app, ["mcp-setup", "cursor"])
            self.assertIn("connected to Cursor", done.output)
            self.assertIn("gittan", self.saved()["mcpServers"])
            self.assertIn("disconnected", run(app, ["mcp-setup", "cursor", "--remove"]).output)
            self.assertEqual(run(app, ["mcp-setup", "claude-desktop"]).exit_code, 1)
            self.assertEqual(run(app, ["mcp-setup", "notepad"]).exit_code, 2)


if __name__ == "__main__":
    unittest.main()
