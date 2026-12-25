"""Downloading the prebuilt Gittan web view: checksum, safe unpack, swap-in."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.hive_install import HiveInstaller, refresh_if_stale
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

    @unittest.skipUnless(importlib.util.find_spec("fcntl"), "the shared lock needs fcntl")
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

    def test_a_cut_off_download_is_a_release_error(self):
        import http.client
        from unittest import mock

        res = mock.MagicMock()
        res.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"abc", 10)
        with mock.patch("urllib.request.urlopen", return_value=res), \
                self.assertRaisesRegex(HiveReleaseError, "Could not download"):
            fetch("https://example.com/gittan-hive.json", 100)

    def test_refuses_plain_http(self):
        with self.assertRaisesRegex(HiveReleaseError, "plain http"):
            fetch("http://example.com/gittan-hive.json", 100)


class HiveInstallCommandTest(unittest.TestCase):
    def setUp(self):
        from typer.testing import CliRunner

        import core.cli_hive  # noqa: F401
        from core.cli_app import app

        self.runner, self.app = CliRunner(), app
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ui = str(Path(self.tmp.name) / "hive")

    def run_cli(self, *args):
        from unittest import mock

        fetcher = _release(_tar(GOOD))
        real = install_release
        with mock.patch("core.cli_hive.install_release",
                        side_effect=lambda ui, **kw: real(ui, **{**kw, "fetcher": fetcher})) as spy:
            result = self.runner.invoke(self.app, ["hive-install", "--ui", self.ui, *args])
        return result, spy

    def test_json_success_and_forwarding(self):
        result, spy = self.run_cli("--manifest", BASE + "gittan-hive.json", "--version", "0.1.0", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["version"], "0.1.0")
        self.assertEqual(spy.call_args.kwargs["location"], BASE + "gittan-hive.json")
        self.assertEqual(spy.call_args.kwargs["expect_version"], "0.1.0")

    def test_json_failure_exits_1(self):
        result, _ = self.run_cli("--manifest", BASE + "gittan-hive.json", "--version", "0.2.0", "--json")
        self.assertEqual(result.exit_code, 1)
        body = json.loads(result.output)
        self.assertFalse(body["ok"])
        self.assertIn("0.2.0", body["error"])


class HomebrewFormulaUpdaterTest(unittest.TestCase):
    def setUp(self):
        import importlib
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        self.mod = importlib.import_module("homebrew_formula")
        self.formula = Path(tempfile.mkdtemp()) / "gittan.rb"
        self.formula.write_text('class Gittan < Formula\n  url "old"\n  sha256 "old"\nend\n')

    def _pypi(self, urls):
        from unittest import mock

        res = mock.MagicMock()
        res.__enter__.return_value = io.BytesIO(json.dumps({"urls": urls}).encode())
        return mock.patch("urllib.request.urlopen", return_value=res)

    def test_updates_url_and_sha(self):
        from unittest import mock

        urls = [{"packagetype": "bdist_wheel", "url": "w", "digests": {"sha256": "c" * 64}},
                {"packagetype": "sdist", "url": "https://x/t-0.6.0.tar.gz", "digests": {"sha256": "b" * 64}}]
        with mock.patch.object(self.mod, "FORMULA", self.formula), self._pypi(urls):
            self.assertEqual(self.mod.main(["0.6.0"]), 0)
        text = self.formula.read_text()
        self.assertIn('url "https://x/t-0.6.0.tar.gz"', text)
        self.assertIn(f'sha256 "{"b" * 64}"', text)

    def test_bad_input_leaves_the_formula_alone(self):
        from unittest import mock

        before = self.formula.read_text()
        with mock.patch.object(self.mod, "FORMULA", self.formula):
            self.assertEqual(self.mod.main(["latest"]), 2)
            wheel_only = [{"packagetype": "bdist_wheel", "url": "w", "digests": {"sha256": "c" * 64}}]
            with self._pypi(wheel_only), self.assertRaises(SystemExit):
                self.mod.main(["0.6.0"])
        self.assertEqual(self.formula.read_text(), before)


class OpenBrowserTest(unittest.TestCase):
    def test_flags_win_then_terminal_and_env(self):
        from core.cli_serve import should_open_browser

        self.assertTrue(should_open_browser(True, False, {"GITTAN_SERVE_NO_OPEN": "1"}))
        self.assertFalse(should_open_browser(False, True, {}))
        self.assertTrue(should_open_browser(None, True, {}))
        self.assertFalse(should_open_browser(None, False, {}))
        self.assertFalse(should_open_browser(None, True, {"GITTAN_SERVE_NO_OPEN": "1"}))


    def test_serve_schedules_the_browser_only_when_asked(self):
        from unittest import mock

        from typer.testing import CliRunner

        import core.cli_serve as cli_serve
        from core.cli_app import app

        with tempfile.TemporaryDirectory() as tmp:
            ui = Path(tmp) / "hive"
            ui.mkdir()
            (ui / "index.html").write_text("<!doctype html>")
            for flag, expected in (("--open", 1), ("--no-open", 0)):
                with mock.patch.object(cli_serve, "make_server"), \
                        mock.patch.object(cli_serve, "serve_until_stopped"), \
                        mock.patch("core.local_bridge.prewarm_report"), \
                        mock.patch.object(cli_serve.threading, "Timer") as timer:
                    result = CliRunner().invoke(app, ["serve", "--ui", str(ui), flag])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(timer.call_count, expected, flag)


class BackgroundDownloadTest(unittest.TestCase):
    @mock.patch("core.hive_release.MIN_HIVE_VERSION", "0.2.0")
    def test_serve_downloads_when_there_is_no_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = Path(tmp) / "hive"
            installer = HiveInstaller()
            self.assertTrue(installer.start_download(ui, BASE + "gittan-hive.json",
                                                     fetcher=_release(_tar(GOOD), version="0.2.0")))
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


class TooOldWebViewTest(unittest.TestCase):
    """Upgrading Gittan alone must not leave a web view that cannot send the serve token."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.ui = self.home / "hive"
        # The rule is under test, not today's version, so a release need not edit these.
        for patcher in (mock.patch("core.hive_release.MIN_HIVE_VERSION", "0.2.0"),
                        mock.patch("core.hive_install.find_hive_source", return_value=None),
                        mock.patch.dict("os.environ", {"GITTAN_HIVE_MANIFEST": BASE + "gittan-hive.json",
                                                       "GITTAN_HIVE_DOWNLOAD": "1"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _installed(self, version):
        self.ui.mkdir(exist_ok=True)
        (self.ui / "index.html").write_text("old", encoding="utf-8")
        (self.ui / "hive-version.json").unlink(missing_ok=True)
        if version:
            (self.ui / "hive-version.json").write_text(json.dumps({"version": version}), encoding="utf-8")

    def _refresh(self, published="0.2.0"):
        new = {**GOOD, "./hive-version.json": json.dumps({"version": published}).encode()}
        installer = HiveInstaller()
        with mock.patch("core.hive_release.fetch", _release(_tar(new), version=published)):
            message = refresh_if_stale(self.ui, installer=installer)
            installer.wait(10)
        return message, installer

    def test_replaces_a_release_older_than_this_engine_needs(self):
        self._installed("0.1.1")
        message, installer = self._refresh()
        self.assertIn("0.1.1 is too old", message)
        self.assertEqual(installer.state, "done")
        self.assertEqual(installed_version(self.ui), "0.2.0")

    def test_leaves_a_new_enough_or_unknown_build_alone(self):
        for version in ("0.2.0", "0.10.0", "1.0.0", None):
            with self.subTest(version=version):
                self._installed(version)
                message, installer = self._refresh()
                self.assertIsNone(message)
                self.assertEqual(installer.state, "idle")
                self.assertEqual((self.ui / "index.html").read_text(encoding="utf-8"), "old")

    def test_a_source_that_is_too_old_replaces_nothing_and_says_why(self):
        self._installed("0.1.1")
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            _, installer = self._refresh(published="0.1.5")
        self.assertEqual(installer.state, "failed")
        self.assertIn("needs web view 0.2.0 or newer", err.getvalue())
        self.assertEqual((self.ui / "index.html").read_text(encoding="utf-8"), "old")

    def test_says_what_to_run_when_downloads_are_off(self):
        self._installed("0.1.1")
        with mock.patch.dict("os.environ", {"GITTAN_HIVE_DOWNLOAD": "0"}):
            message, installer = self._refresh()
        self.assertIn("gittan hive-install", message)
        self.assertEqual(installer.state, "idle")


if __name__ == "__main__":
    unittest.main()
