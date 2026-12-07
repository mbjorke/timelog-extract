"""`gittan serve` hands out the web view, answers a browser, and takes over its port from an earlier run."""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.local_bridge import BridgeConfig, make_server
from core.serve_ui import probe, take_over, ui_file, ui_ready


def _ui(tmp: str) -> Path:
    ui = Path(tmp) / "hive"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>hive</title>", encoding="utf-8")
    (ui / "assets" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
    (ui / ".env").write_text("SECRET=1", encoding="utf-8")
    return ui


class UiFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ui = _ui(self.tmp.name)
        (Path(self.tmp.name) / "outside.txt").write_text("no", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_app_pages_get_index_and_assets_are_files(self):
        self.assertTrue(ui_ready(self.ui))
        self.assertEqual(ui_file(self.ui, "/").name, "index.html")
        self.assertEqual(ui_file(self.ui, "/demo/week").name, "index.html")
        self.assertEqual(ui_file(self.ui, "/assets/index-abc.js").name, "index-abc.js")
        self.assertIsNone(ui_file(self.ui, "/assets/missing.js"))

    def test_nothing_outside_the_folder_or_hidden(self):
        for path in ("/../outside.txt", "/%2e%2e/outside.txt", "/assets/../../outside.txt", "/.env", "/a\\..\\b"):
            self.assertIsNone(ui_file(self.ui, path), path)
        link = self.ui / "link.txt"
        link.symlink_to(Path(self.tmp.name) / "outside.txt")
        self.assertIsNone(ui_file(self.ui, "/link.txt"))


class TakeOverTests(unittest.TestCase):
    def test_leaves_a_foreign_program_alone(self):
        killed = []
        ok, msg = take_over(8787, probe_fn=lambda p: None, kill_fn=lambda *a: killed.append(a))
        self.assertFalse(ok)
        self.assertIn("another program", msg)
        self.assertEqual(killed, [])

    def test_stops_an_earlier_gittan_by_its_pid(self):
        state = {"alive": True}
        killed = []

        def kill(pid, sig):
            killed.append((pid, sig))
            state["alive"] = False

        ok, msg = take_over(
            8787,
            probe_fn=lambda p: {"ok": True, "gittan": "0.5.0", "pid": 4242} if state["alive"] else None,
            pid_fn=lambda p: None,
            kill_fn=kill,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(killed, [(4242, signal.SIGTERM)])

    def test_older_gittan_without_pid_is_found_by_port(self):
        state = {"alive": True}
        ok, _ = take_over(
            8787,
            probe_fn=lambda p: {"ok": True, "gittan": "0.5.0"} if state["alive"] else None,
            pid_fn=lambda p: 777,
            kill_fn=lambda pid, sig: state.update(alive=False),
        )
        self.assertTrue(ok)

    def test_unknown_pid_says_it_is_already_running(self):
        ok, msg = take_over(8787, probe_fn=lambda p: {"ok": True, "gittan": "0.5.0"}, pid_fn=lambda p: None)
        self.assertFalse(ok)
        self.assertIn("already running", msg)


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name)
        (home / "timelog_projects.json").write_text('{"projects": []}', encoding="utf-8")
        self.config = BridgeConfig(port=0, projects_config=home / "timelog_projects.json")
        self.server = make_server(self.config)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.config.port, timeout=10)
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.config.port}"})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, res.getheader("Content-Type") or "", data

    def test_health_answers_a_browser_with_its_pid(self):
        status, _, data = self.get("/__gittan/health")
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["ok"])
        self.assertEqual(body["pid"], os.getpid())
        self.assertEqual(probe(self.config.port)["pid"], os.getpid())

    def test_status_page_without_a_web_view(self):
        status, kind, data = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", kind)
        self.assertIn(b"Gittan serve is running", data)
        self.assertIn(b"npm run hive:install", data)
        self.assertEqual(self.get("/demo/week")[0], 404)

    def test_serves_the_web_view(self):
        self.config.ui_dir = _ui(self.tmp.name)
        status, kind, data = self.get("/demo/week")
        self.assertEqual((status, data), (200, b"<!doctype html><title>hive</title>"))
        self.assertIn("text/html", kind)
        status, kind, _ = self.get("/assets/index-abc.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", kind)
        self.assertEqual(self.get("/.env")[0], 404)
        self.assertEqual(self.get("/gittan-report.json")[0], 404)  # the app reads this as "no export"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RealTakeOverTest(unittest.TestCase):
    """Two real `gittan serve` processes: the second replaces the first."""

    def test_second_serve_replaces_the_first(self):
        port = _free_port()
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "GITTAN_HOME": tmp, "HOME": tmp}
            cmd = [sys.executable, "-c", "import timelog_extract; timelog_extract.main()", "serve", "--port", str(port)]
            first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                for _ in range(100):
                    if probe(port):
                        break
                    time.sleep(0.1)
                self.assertEqual(probe(port)["pid"], first.pid)
                second = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    first.wait(timeout=15)
                    for _ in range(100):
                        found = probe(port)
                        if found and found.get("pid") == second.pid:
                            break
                        time.sleep(0.1)
                    self.assertEqual(probe(port)["pid"], second.pid)
                finally:
                    second.terminate()
                    second.communicate(timeout=10)
            finally:
                if first.poll() is None:
                    first.kill()
                first.communicate(timeout=10)


if __name__ == "__main__":
    unittest.main()
