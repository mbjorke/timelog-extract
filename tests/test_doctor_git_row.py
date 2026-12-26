"""The doctor row for code projects without git, and the button behind it."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.table import Table

from core import doctor_git_row
from core.doctor_json import table_checks
from core.local_bridge import BridgeConfig, handle
from outputs.terminal_theme import WARN_ICON


class GitRowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patch = mock.patch.object(Path, "home", return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def checks(self, git=False):
        table = Table("Source", "Status", "Detail")
        with mock.patch.object(doctor_git_row, "git_available", return_value=git):
            doctor_git_row.add_git_row(table, warn_icon=WARN_ICON, style_muted="dim")
        return table_checks(table)

    def project(self, rel, mark):
        folder = self.home / rel
        folder.mkdir(parents=True)
        (folder / mark).touch()

    def test_quiet_without_code_or_with_git(self):
        (self.home / "Documents").mkdir()
        self.assertEqual(self.checks(), [])
        self.project("code/shop", "package.json")
        self.assertEqual(self.checks(git=True), [])

    def test_counts_projects_and_those_with_history(self):
        self.project("code/shop", "package.json")
        self.project("code/client/site", ".git")
        self.project("notes-app", "pyproject.toml")
        (check,) = self.checks()
        self.assertEqual((check["status"], check["fix"]["key"]), ("warn", "git_missing"))
        self.assertIn("3 code project(s), 1 with git history", check["detail"])

    def test_the_button_opens_apples_dialog_only_on_a_mac(self):
        config = BridgeConfig(port=0, projects_config="none.json")
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            with mock.patch.object(doctor_git_row.sys, "platform", "darwin"):
                self.assertTrue(handle("git-install", {}, config)[1]["data"]["opened"])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/xcode-select", "--install"])
            run.reset_mock()
            with mock.patch.object(doctor_git_row.sys, "platform", "linux"):
                self.assertFalse(handle("git-install", {}, config)[1]["data"]["opened"])
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
