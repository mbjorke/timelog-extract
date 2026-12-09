"""Downloading the prebuilt Gittan web view: checksum, safe unpack, swap-in."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from core.hive_install import HiveInstaller
from core.hive_release import (
    HiveReleaseError,
    fetch,
    install_release,
    installed_version,
    manifest_location,
    parse_manifest,
)

BASE = "https://github.com/acme/hive-releases/releases/download/hive-v0.1.0/"


def _tar(files: dict[str, bytes], extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if extra:
            extra(tar)
    return buf.getvalue()


def _release(archive: bytes, version="0.1.0", **override):
    manifest = {"name": "gittan-hive", "version": version, "file": f"gittan-hive-{version}.tar.gz",
                "sha256": hashlib.sha256(archive).hexdigest(), "size": len(archive), **override}
    served = {BASE + "gittan-hive.json": json.dumps(manifest).encode(), BASE + manifest["file"]: archive}

    def fetcher(url, limit):
        if url not in served:
            raise HiveReleaseError(f"No web view release at {url}.")
        return served[url]

    return fetcher


GOOD = {"./index.html": b"<!doctype html>", "./assets/app.js": b"x", "./hive-version.json": b'{"version": "0.1.0"}'}


class InstallReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ui = Path(self.tmp.name) / "hive"

    def install(self, fetcher):
        return install_release(self.ui, location=BASE + "gittan-hive.json", fetcher=fetcher)

    def test_installs_and_reports_the_version(self):
        got = self.install(_release(_tar(GOOD)))
        self.assertEqual(got.version, "0.1.0")
        self.assertEqual((self.ui / "index.html").read_bytes(), b"<!doctype html>")
        self.assertEqual(installed_version(self.ui), "0.1.0")
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["hive"])  # no leftovers

    def test_replaces_an_older_copy(self):
        self.ui.mkdir()
        (self.ui / "index.html").write_text("old")
        (self.ui / "stale.js").write_text("old")
        self.install(_release(_tar(GOOD)))
        self.assertFalse((self.ui / "stale.js").exists())

    def test_old_copy_comes_back_when_the_swap_fails(self):
        from unittest import mock

        self.ui.mkdir()
        (self.ui / "index.html").write_text("old")
        real_rename = Path.rename

        def rename(path, target):
            if path.name == "hive.new":
                raise OSError("disk full")
            return real_rename(path, target)

        with mock.patch.object(Path, "rename", rename), self.assertRaises(HiveReleaseError):
            self.install(_release(_tar(GOOD)))
        self.assertEqual((self.ui / "index.html").read_text(), "old")

    def test_checksum_mismatch_installs_nothing(self):
        archive = _tar(GOOD)
        with self.assertRaisesRegex(HiveReleaseError, "checksum"):
            self.install(_release(archive, sha256="0" * 64))
        self.assertFalse(self.ui.exists())

    def test_size_mismatch_installs_nothing(self):
        archive = _tar(GOOD)
        with self.assertRaisesRegex(HiveReleaseError, "bytes"):
            self.install(_release(archive, size=len(archive) + 1))

    def test_keeps_the_old_copy_when_the_new_one_is_bad(self):
        self.ui.mkdir()
        (self.ui / "index.html").write_text("old")
        with self.assertRaisesRegex(HiveReleaseError, "unsafe path"):
            self.install(_release(_tar({**GOOD, "../escape.txt": b"x"})))
        self.assertEqual((self.ui / "index.html").read_text(), "old")
        self.assertFalse((Path(self.tmp.name) / "escape.txt").exists())

    def test_refuses_absolute_paths_and_links(self):
        with self.assertRaisesRegex(HiveReleaseError, "unsafe path"):
            self.install(_release(_tar({**GOOD, "/etc/x": b"x"})))

        def link(tar):
            info = tarfile.TarInfo("./evil")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)

        with self.assertRaisesRegex(HiveReleaseError, "plain files"):
            self.install(_release(_tar(GOOD, extra=link)))

    def test_a_pinned_version_must_match_the_manifest(self):
        with self.assertRaisesRegex(HiveReleaseError, "Asked for web view 0.2.0"):
            install_release(self.ui, location=BASE + "gittan-hive.json", fetcher=_release(_tar(GOOD)),
                            expect_version="0.2.0")
        self.assertFalse(self.ui.exists())
        self.assertEqual(install_release(self.ui, location=BASE + "gittan-hive.json", fetcher=_release(_tar(GOOD)),
                                         expect_version="v0.1.0").version, "0.1.0")

    def test_cli_waits_for_the_shared_lock(self):
        from core.hive_install import install_lock

        with install_lock(Path(self.tmp.name)):
            with self.assertRaises(TimeoutError):
                with install_lock(Path(self.tmp.name), timeout=0.2):
                    pass

    def test_needs_an_index_page(self):
        with self.assertRaisesRegex(HiveReleaseError, "index.html"):
            self.install(_release(_tar({"./app.js": b"x"})))


class ManifestTest(unittest.TestCase):
    def test_archive_sits_next_to_the_manifest(self):
        m = parse_manifest(json.dumps({"version": "0.2.0", "file": "gittan-hive-0.2.0.tar.gz",
                                       "sha256": "a" * 64, "size": 10}).encode(), BASE + "gittan-hive.json")
        self.assertEqual(m.url, BASE + "gittan-hive-0.2.0.tar.gz")
        local = parse_manifest(json.dumps({"version": "0.2.0", "file": "gittan-hive-0.2.0.tar.gz",
                                           "sha256": "a" * 64, "size": 10}).encode(), "/tmp/rel/gittan-hive.json")
        self.assertEqual(local.url, "/tmp/rel/gittan-hive-0.2.0.tar.gz")

    def test_refuses_a_file_name_with_a_path(self):
        with self.assertRaisesRegex(HiveReleaseError, "tar.gz"):
            parse_manifest(json.dumps({"version": "0.2.0", "file": "../x.tar.gz", "sha256": "a" * 64,
                                       "size": 10}).encode(), BASE + "gittan-hive.json")

    def test_where_releases_come_from(self):
        home = Path(tempfile.mkdtemp())
        self.assertTrue(manifest_location(home, env={}).endswith("/releases/latest/download/gittan-hive.json"))
        self.assertIn("/releases/download/hive-v0.3.1/", manifest_location(home, version="v0.3.1", env={}))
        self.assertEqual(manifest_location(home, env={"GITTAN_HIVE_MANIFEST": "/x/gittan-hive.json"}), "/x/gittan-hive.json")
        self.assertEqual(manifest_location(home, explicit="/y.json", env={"GITTAN_HIVE_MANIFEST": "/x"}), "/y.json")
        with self.assertRaises(HiveReleaseError):
            manifest_location(home, version="latest; rm", env={})

    def test_refuses_plain_http(self):
        with self.assertRaisesRegex(HiveReleaseError, "plain http"):
            fetch("http://example.com/gittan-hive.json", 100)


class BackgroundDownloadTest(unittest.TestCase):
    def test_serve_downloads_when_there_is_no_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = Path(tmp) / "hive"
            installer = HiveInstaller()
            self.assertTrue(installer.start_download(ui, BASE + "gittan-hive.json", fetcher=_release(_tar(GOOD))))
            installer.wait(10)
            self.assertEqual((installer.state, installer.kind), ("done", "download"))
            self.assertTrue((ui / "index.html").is_file())

    def test_failure_is_shown_on_the_status_page(self):
        from core.serve_ui import status_page

        with tempfile.TemporaryDirectory() as tmp:
            installer = HiveInstaller()
            installer.start_download(Path(tmp) / "hive", BASE + "missing.json", fetcher=_release(_tar(GOOD)))
            installer.wait(10)
            self.assertEqual(installer.state, "failed")
            page = status_page("0.5.0", installer)
            self.assertIn("Downloading the web view did not work", page)
            self.assertIn("gittan hive-install", page)


if __name__ == "__main__":
    unittest.main()
