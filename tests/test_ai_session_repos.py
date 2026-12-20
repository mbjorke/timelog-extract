"""Onboarding finds repos wherever a freelancer keeps code (GH: onboarding UX walk)."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.ai_session_repos import ai_session_repo_dirs
from core.git_project_bootstrap import _workspace_scan_roots, iter_workspace_git_repos


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    return path


def _session(home: Path, name: str, cwd: Path, age_days: float = 0) -> Path:
    folder = home / ".claude" / "projects" / name
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{name}.jsonl"
    lines = [json.dumps({"type": "summary"}), json.dumps({"type": "user", "cwd": str(cwd)})]
    f.write_text("\n".join(lines) + "\n")
    if age_days:
        then = time.time() - age_days * 86400
        os.utime(f, (then, then))
    return f


class AiSessionRepoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name).resolve()
        patcher = mock.patch("pathlib.Path.home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_repo_outside_the_usual_roots_is_found_from_a_session(self):
        repo = _repo(self.home / "clients" / "acme" / "portal")
        (repo / "web").mkdir()
        _session(self.home, "acme", repo / "web")  # session started in a subfolder
        self.assertEqual(ai_session_repo_dirs(), [repo])
        self.assertIn(repo, iter_workspace_git_repos())

    def test_old_sessions_and_non_repos_are_ignored(self):
        old = _repo(self.home / "clients" / "old")
        _session(self.home, "old", old, age_days=200)
        notes = self.home / "notes"
        notes.mkdir()
        _session(self.home, "notes", notes)
        _session(self.home, "home", self.home)  # never offer ~ itself
        self.assertEqual(ai_session_repo_dirs(), [])

    def test_a_symlink_to_home_is_not_offered(self):
        (self.home / ".git").mkdir()  # dotfiles repo in ~
        alias = self.home / "clients" / "me"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(self.home)
        _session(self.home, "alias", alias)
        self.assertEqual(ai_session_repo_dirs(), [])

    def test_two_sessions_in_one_repo_give_one_entry(self):
        repo = _repo(self.home / "clients" / "acme")
        _session(self.home, "a", repo)
        _session(self.home, "b", repo)
        self.assertEqual(ai_session_repo_dirs(), [repo])

    def test_no_claude_folder_means_nothing(self):
        self.assertEqual(ai_session_repo_dirs(), [])


class WorkspaceRootTests(unittest.TestCase):
    def test_src_and_sites_are_scanned_and_case_variants_count_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            for name in ("src", "Sites", "Workspace", "Music"):
                (home / name).mkdir()
            with mock.patch("pathlib.Path.home", return_value=home):
                roots = _workspace_scan_roots()
                sara = _repo(home / "src" / "norrsken" / "etl")
                johan = _repo(home / "Sites" / "theme")
                repos = iter_workspace_git_repos()
        names = {r.name for r in roots}
        self.assertTrue({"src", "Sites", "Workspace"} <= names)
        self.assertNotIn("Music", names)
        self.assertIn(sara, repos)
        self.assertIn(johan, repos)

    def test_case_variants_that_are_different_folders_both_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            (home / "Code").mkdir()
            try:
                (home / "code").mkdir()
            except FileExistsError:
                self.skipTest("case-insensitive filesystem")
            with mock.patch("pathlib.Path.home", return_value=home):
                a = _repo(home / "Code" / "client" / "a")
                b = _repo(home / "code" / "client" / "b")
                repos = iter_workspace_git_repos()
        self.assertIn(a, repos)
        self.assertIn(b, repos)


if __name__ == "__main__":
    unittest.main()
