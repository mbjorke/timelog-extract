"""`gittan serve` installs the web view from the person's own gittan-hive clone when none is installed."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.hive_install import (
    STAMP_NAME,
    HiveInstaller,
    _InstallLock,
    auto_install,
    built_from,
    clone_head,
    find_hive_source,
    is_hive_source,
    refresh_if_stale,
    remember_hive_source,
)
from core.serve_ui import status_page


def _clone(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "package.json").write_text(json.dumps({"scripts": {"hive:install": "node dev/hive-install.mjs"}}), encoding="utf-8")
    return path


class FindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.gittan = self.home / ".gittan"
        self.gittan.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_a_clone_in_the_usual_code_folder(self):
        clone = _clone(self.home / "Workspace" / "Project" / "briox-buddy")
        self.assertEqual(find_hive_source(self.gittan, home=self.home, env={}), clone)

    def test_ignores_folders_without_the_install_script(self):
        other = self.home / "code" / "gittan-hive"
        other.mkdir(parents=True)
        (other / "package.json").write_text('{"scripts": {"dev": "vite"}}', encoding="utf-8")
        self.assertFalse(is_hive_source(other))
        self.assertIsNone(find_hive_source(self.gittan, home=self.home, env={}))

    def test_env_and_remembered_folder_win(self):
        _clone(self.home / "Workspace" / "Project" / "briox-buddy")
        mine = _clone(self.home / "elsewhere" / "hive")
        remember_hive_source(mine, self.gittan)
        self.assertEqual(find_hive_source(self.gittan, home=self.home, env={}), mine)
        env_one = _clone(self.home / "env" / "hive")
        self.assertEqual(find_hive_source(self.gittan, home=self.home, env={"GITTAN_HIVE_SRC": str(env_one)}), env_one)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clone = _clone(self.root / "briox-buddy")
        self.ui_dir = self.root / ".gittan" / "hive"

    def tearDown(self):
        self.tmp.cleanup()

    def test_runs_npm_install_then_hive_install_into_gittan_home(self):
        calls = []

        def runner(cmd, cwd, env):
            calls.append((cmd[1:], cwd, env["GITTAN_HOME"]))
            return True, ""

        installer = HiveInstaller(runner)
        msg = auto_install(self.ui_dir, explicit_source=self.clone, installer=installer, npm="npm")
        installer.wait(5)
        self.assertIn("Installing the web view", msg)
        self.assertEqual(installer.state, "done")
        self.assertEqual([c[0][:2] for c in calls], [["install", "--no-audit"], ["run", "hive:install"]])
        self.assertTrue(all(c[1] == self.clone and c[2] == str(self.ui_dir.parent) for c in calls))
        # the folder is remembered for the next start
        self.assertEqual(find_hive_source(self.ui_dir.parent, home=self.root / "nohome", env={}), self.clone)

    def test_a_failed_build_is_shown_on_the_status_page(self):
        installer = HiveInstaller(lambda cmd, cwd, env: (cmd[1] != "run", "vite: boom"))
        auto_install(self.ui_dir, explicit_source=self.clone, installer=installer, npm="npm")
        installer.wait(5)
        self.assertEqual(installer.state, "failed")
        page = status_page("0.5.0", installer)
        self.assertIn("vite: boom", page)
        self.assertNotIn('http-equiv="refresh"', page)

    def test_installing_page_reloads_itself(self):
        installer = HiveInstaller()
        installer.state, installer.source = "installing", self.clone
        page = status_page("0.5.0", installer)
        self.assertIn('http-equiv="refresh"', page)
        self.assertIn("Setting up the Gittan web view", page)

    def test_says_what_is_missing(self):
        installer = HiveInstaller(lambda *a: (True, ""))
        # Not the developer's own clones: discovery finds nothing here.
        with mock.patch("core.hive_install.find_hive_source", return_value=None), \
                mock.patch.dict(os.environ, {"GITTAN_HIVE_DOWNLOAD": "0"}):
            msg = auto_install(self.root / "empty" / "hive", installer=installer, npm="npm")
        self.assertIn("not installed", msg)
        self.assertEqual(installer.state, "idle")
        msg = auto_install(self.ui_dir, explicit_source=self.clone, installer=installer, npm="")
        self.assertIn("npm is not installed", msg)

    def test_remembers_the_clone_as_an_absolute_path(self):
        cwd = os.getcwd()
        os.chdir(self.clone.parent)
        try:
            remember_hive_source(Path(self.clone.name), self.ui_dir.parent)
        finally:
            os.chdir(cwd)
        saved = json.loads((self.ui_dir.parent / "serve.json").read_text(encoding="utf-8"))["hive_source"]
        self.assertEqual(Path(saved), self.clone.resolve())

    @unittest.skipUnless(os.name == "posix", "the shared build lock uses flock")
    def test_waits_for_a_build_that_is_still_running(self):
        held = _InstallLock(self.ui_dir.parent)
        self.assertTrue(held.acquire(1))
        calls = []
        installer = HiveInstaller(lambda cmd, cwd, env: (calls.append(cmd) or True, ""))
        installer.start(self.clone, self.ui_dir.parent, "npm")
        time.sleep(0.8)
        self.assertEqual(calls, [], "a second build must not start while the first holds the lock")
        # the earlier build finishes the web view, then lets go
        self.ui_dir.mkdir(parents=True)
        (self.ui_dir / "index.html").write_text("<html></html>", encoding="utf-8")
        held.release()
        installer.wait(5)
        self.assertEqual(installer.state, "done")
        self.assertEqual(calls, [])

    def test_a_lock_that_cannot_be_made_fails_the_setup(self):
        installer = HiveInstaller(lambda *a: (True, ""))
        with mock.patch.object(_InstallLock, "acquire", side_effect=PermissionError("read-only")):
            installer.start(self.clone, self.ui_dir.parent, "npm")
            installer.wait(5)
        self.assertEqual(installer.state, "failed")
        self.assertIn("read-only", installer.detail)

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_stop_ends_the_running_build(self):
        installer = HiveInstaller()
        slow = [sys.executable, "-c", "import time; time.sleep(60)"]
        installer.runner = lambda cmd, cwd, env: HiveInstaller._run(installer, slow, cwd, env)
        installer.start(self.clone, self.ui_dir.parent, "npm")
        for _ in range(50):
            if installer._proc is not None:
                break
            time.sleep(0.1)
        proc = installer._proc
        self.assertIsNotNone(proc)
        started = time.monotonic()
        installer.stop()
        installer.wait(10)
        self.assertIsNotNone(proc.poll())
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(installer.state, "failed")


if __name__ == "__main__":
    unittest.main()


class RefreshTests(unittest.TestCase):
    """A pulled clone shows up at the next `gittan serve` without a manual rebuild."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clone = _clone(self.root / "briox-buddy")
        self.ui_dir = self.root / ".gittan" / "hive"
        self.ui_dir.mkdir(parents=True)
        (self.ui_dir / "index.html").write_text("<html>old</html>", encoding="utf-8")
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def _runner(self, cmd, cwd, env):
        self.calls.append(cmd[1:])
        if cmd[1] == "run":  # like dev/hive-install.mjs: replace the whole folder
            (self.ui_dir / STAMP_NAME).unlink(missing_ok=True)
            (self.ui_dir / "index.html").write_text("<html>new</html>", encoding="utf-8")
        return True, ""

    def _refresh(self, head):
        installer = HiveInstaller(self._runner)
        msg = refresh_if_stale(self.ui_dir, explicit_source=self.clone, installer=installer, npm="npm", head=lambda _: head)
        installer.wait(5)
        return msg, installer

    def test_rebuilds_a_build_with_no_record_of_its_commit(self):
        msg, installer = self._refresh("a" * 40)
        self.assertIn("Updating the web view", msg)
        self.assertEqual(installer.state, "done")
        self.assertIn(["run", "hive:install"], self.calls)
        self.assertEqual(built_from(self.ui_dir), "a" * 40)
        self.assertIn("new", (self.ui_dir / "index.html").read_text(encoding="utf-8"))

    def test_leaves_a_build_of_the_same_commit_alone(self):
        (self.ui_dir / STAMP_NAME).write_text(json.dumps({"commit": "b" * 40}), encoding="utf-8")
        msg, installer = self._refresh("b" * 40)
        self.assertIsNone(msg)
        self.assertEqual(self.calls, [])
        self.assertEqual(installer.state, "idle")

    def test_rebuilds_after_a_pull(self):
        (self.ui_dir / STAMP_NAME).write_text(json.dumps({"commit": "b" * 40}), encoding="utf-8")
        msg, _ = self._refresh("c" * 40)
        self.assertIn("ccccccc", msg)
        self.assertEqual(built_from(self.ui_dir), "c" * 40)

    def test_does_nothing_without_git_or_without_a_clone(self):
        msg, _ = self._refresh(None)
        self.assertIsNone(msg)
        with mock.patch("core.hive_install.find_hive_source", return_value=None):
            self.assertIsNone(refresh_if_stale(self.ui_dir, installer=HiveInstaller(self._runner), npm="npm"))
        self.assertEqual(self.calls, [])

    def test_clone_head_reads_the_checked_out_commit(self):
        import subprocess

        repo = self.root / "repo"
        repo.mkdir()
        try:
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                            "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git not available")
        head = clone_head(repo)
        self.assertIsNotNone(head)
        self.assertEqual(len(head), 40)
        self.assertIsNone(clone_head(self.root / "not-a-repo"))
