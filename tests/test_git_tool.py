import subprocess
import unittest
from pathlib import Path
from unittest import mock

from core import git_tool
from core.workspace_root import runtime_workspace_root


class GitToolTests(unittest.TestCase):
    def setUp(self):
        known = mock.patch.object(git_tool, "_found", False)
        known.start()
        self.addCleanup(known.stop)

    def on_mac(self, found, tools):
        done = subprocess.CompletedProcess([], 0 if tools else 2, "", "")
        for patch in (mock.patch.object(git_tool.sys, "platform", "darwin"),
                      mock.patch.object(git_tool.shutil, "which", return_value=found)):
            patch.start()
            self.addCleanup(patch.stop)
        run = mock.patch.object(subprocess, "run", return_value=done)
        self.addCleanup(run.stop)
        return run.start()

    def test_the_apple_placeholder_is_never_run(self):
        run = self.on_mac("/usr/bin/git", tools=False)
        self.assertEqual(runtime_workspace_root(), Path.cwd().resolve())
        self.assertEqual([c.args[0] for c in run.call_args_list], [["/usr/bin/xcode-select", "-p"]])

    def test_git_is_used_when_the_tools_are_there(self):
        self.on_mac("/usr/bin/git", tools=True)
        self.assertEqual(git_tool.git_command(), "git")

    def test_another_git_is_not_questioned(self):
        run = self.on_mac("/opt/homebrew/bin/git", tools=False)
        self.assertTrue(git_tool.git_available())
        run.assert_not_called()

    def test_git_installed_while_running_is_noticed(self):
        run = self.on_mac("/usr/bin/git", tools=False)
        self.assertFalse(git_tool.git_available())
        run.return_value = subprocess.CompletedProcess([], 0, "", "")
        self.assertTrue(git_tool.git_available())

    def test_no_git_at_all(self):
        self.on_mac(None, tools=False)
        with self.assertRaises(FileNotFoundError):
            git_tool.git_command()


if __name__ == "__main__":
    unittest.main()
