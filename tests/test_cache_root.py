"""Files that can be built again live outside ``~/.gittan``, which is backed up and pushed."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import bridge_report_cache as reports
from core.config import cache_root, gittan_data_dir, private_cache_root


class CacheRootTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in ("GITTAN_HOME", "XDG_CACHE_HOME")}
        for patch in (
            mock.patch.dict(os.environ, {**env, "HOME": str(self.home)}, clear=True),
            mock.patch("pathlib.Path.home", return_value=self.home),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.data = self.home / ".gittan"

    def _on(self, platform: str) -> Path:
        with mock.patch("core.config.sys.platform", platform):
            return cache_root(self.data)

    def test_the_computers_own_cache_folder(self):
        self.assertEqual(self._on("darwin"), self.home / "Library" / "Caches" / "gittan")
        self.assertEqual(self._on("linux"), self.home / ".cache" / "gittan")
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.home / "x")}):
            self.assertEqual(self._on("linux"), self.home / "x" / "gittan")
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative"}):
            self.assertEqual(self._on("linux"), self.home / ".cache" / "gittan")

    def test_a_chosen_data_directory_keeps_its_cache_inside_and_out_of_git(self):
        chosen = self.home / "sandbox"
        with mock.patch.dict(os.environ, {"GITTAN_HOME": str(chosen)}):
            root = private_cache_root(gittan_data_dir())
        self.assertEqual(root, chosen / "cache")
        self.assertIn("*", (root / ".gitignore").read_text(encoding="utf-8").splitlines())
        self.assertFalse((self.home / ".cache").exists())

    def test_old_files_move_and_the_persons_own_stay(self):
        old = self.data / "cache"
        (old / "serve").mkdir(parents=True)
        (old / ".gitignore").write_text("*\n", encoding="utf-8")
        (old / "lovable-titles.json").write_text("{}", encoding="utf-8")
        with mock.patch("core.bridge_report_cache.cache_dir", return_value=old / "serve"):
            reports._write_disk(self.data, "report-a", '{"days": {}}')
        (old / "serve" / "notes.txt").write_text("mine", encoding="utf-8")

        _age, output = reports._read_disk(self.data, "report-a")
        self.assertEqual(output, '{"days": {}}')
        root = cache_root(self.data)
        self.assertTrue((root / "lovable-titles.json").is_file())
        self.assertEqual((root / "serve" / "report-a.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in old.rglob("*") if p.is_file()], ["notes.txt"])

        (old / "serve" / "notes.txt").unlink()
        cache_root(self.data)
        self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
