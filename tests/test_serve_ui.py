"""`gittan serve` hands out the web view, answers a browser, and takes over its port from an earlier run."""

from __future__ import annotations

import http.client
import json
import os
import shutil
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
from core.serve_ui import probe, take_over, ui_file, ui_ready, verified_pid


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

    def file(self, path):
        hit = ui_file(self.ui, path)
        return None if hit is None else (hit[0].name, hit[1])

    def test_app_pages_get_index_and_assets_are_files(self):
        self.assertTrue(ui_ready(self.ui))
        self.assertEqual(self.file("/"), ("index.html", True))
        self.assertEqual(self.file("/demo/week"), ("index.html", True))
        self.assertEqual(self.file("/assets/index-abc.js"), ("index-abc.js", False))
        self.assertIsNone(self.file("/assets/missing.js"))
        self.assertIsNone(self.file("/assets/logo"))  # never the app under assets/

    def test_nothing_outside_the_folder_or_hidden(self):
        for path in ("/../outside.txt", "/%2e%2e/outside.txt", "/assets/../../outside.txt", "/.env", "/a\\..\\b"):
            self.assertIsNone(ui_file(self.ui, path), path)
        link = self.ui / "link.txt"
        link.symlink_to(Path(self.tmp.name) / "outside.txt")
        self.assertIsNone(ui_file(self.ui, "/link.txt"))

    def test_linked_index_files_do_not_escape(self):
        outside = Path(self.tmp.name) / "outside.html"
        outside.write_text("secret", encoding="utf-8")
        (self.ui / "docs").mkdir()
        (self.ui / "docs" / "index.html").symlink_to(outside)
        hit = ui_file(self.ui, "/docs")
        self.assertTrue(hit is None or hit[0] == (self.ui / "index.html").resolve())
        (self.ui / "index.html").unlink()
        (self.ui / "index.html").symlink_to(outside)
        self.assertIsNone(ui_file(self.ui, "/"))
        self.assertIsNone(ui_file(self.ui, "/demo/week"))


GITTAN = "/usr/bin/python3 -c import timelog_extract; timelog_extract.main() serve"


class TakeOverTests(unittest.TestCase):
    def test_leaves_a_foreign_program_alone(self):
        killed = []
        ok, msg = take_over(8787, probe_fn=lambda p: None, kill_fn=lambda *a: killed.append(a))
        self.assertFalse(ok)
        self.assertIn("another program", msg)
        self.assertEqual(killed, [])

    def test_stops_an_earlier_gittan_confirmed_by_the_system(self):
        state = {"alive": True}
        killed = []

        def kill(pid, sig):
            killed.append((pid, sig))
            state["alive"] = False

        ok, msg = take_over(
            8787,
            probe_fn=lambda p: {"ok": True, "gittan": "0.5.0", "pid": 4242} if state["alive"] else None,
            pid_fn=lambda p: 4242,
            command_fn=lambda pid: GITTAN,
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
            command_fn=lambda pid: "/opt/homebrew/bin/python3 /Users/x/.local/bin/timelog-extract serve",
            kill_fn=lambda pid, sig: state.update(alive=False),
        )
        self.assertTrue(ok)

    def test_never_signals_a_pid_it_cannot_confirm(self):
        # A fake health answer cannot steer the signal: bad pids, a pid that is
        # not the listener, or a listener that is not gittan serve.
        cases = [
            dict(claimed=4242, listener=None, command=GITTAN),
            dict(claimed=-1, listener=None, command=GITTAN),
            dict(claimed=0, listener=None, command=GITTAN),
            dict(claimed=1, listener=None, command=GITTAN),
            dict(claimed=True, listener=None, command=GITTAN),
            dict(claimed=555, listener=4242, command=GITTAN),
            dict(claimed=None, listener=4242, command="/usr/sbin/nginx"),
            dict(claimed=os.getpid(), listener=None, command=GITTAN),
        ]
        for case in cases:
            pid = verified_pid(8787, case["claimed"], lambda p, c=case: c["listener"], lambda p, c=case: c["command"])
            self.assertIsNone(pid, case)
            killed = []
            ok, msg = take_over(
                8787,
                probe_fn=lambda p, c=case: {"ok": True, "gittan": "fake", "pid": c["claimed"]},
                pid_fn=lambda p, c=case: c["listener"],
                command_fn=lambda p, c=case: c["command"],
                kill_fn=lambda *a: killed.append(a),
            )
            self.assertFalse(ok)
            self.assertIn("already running", msg)
            self.assertEqual(killed, [], case)


class GracefulStopTests(unittest.TestCase):
    """A real bridge process gets SIGTERM while a save runs; the save still completes."""

    def test_sigterm_lets_a_write_in_flight_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "written"
            code = (
                "import json, sys, threading, time, urllib.request\n"
                "from pathlib import Path\n"
                "from core.local_bridge import BridgeConfig, make_server\n"
                "from core.serve_ui import serve_until_stopped\n"
                "marker = Path(sys.argv[1])\n"
                "def runner(args):\n"
                "    print('writing', flush=True)\n"
                "    time.sleep(1.5)\n"
                "    marker.write_text('done')\n"
                "    return True, json.dumps({'changed': True})\n"
                "cfg = BridgeConfig(port=0, projects_config=marker.parent / 'p.json', runner=runner)\n"
                "srv = make_server(cfg)\n"
                "def post():\n"
                "    req = urllib.request.Request(f'http://127.0.0.1:{cfg.port}/__gittan/projects',\n"
                "        data=json.dumps({'action': 'set', 'project': 'p', 'addTerms': ['x']}).encode(),\n"
                "        headers={'Content-Type': 'application/json'}, method='POST')\n"
                "    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
                "    try:\n"
                "        opener.open(req, timeout=10).read()\n"
                "    except OSError:\n"
                "        pass\n"
                "threading.Thread(target=post, daemon=True).start()\n"
                "serve_until_stopped(srv, cfg.lock)\n"
                "print('exited', flush=True)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", code, str(marker)],
                cwd=str(Path(__file__).resolve().parents[1]),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            )
            self.assertEqual(proc.stdout.readline().strip(), "writing")
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=20)
            self.assertEqual(marker.read_text(), "done")
            self.assertIn("exited", out)
            self.assertEqual(proc.returncode, 0)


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
        self.assertIn(b"gittan hive-install", data)
        self.assertEqual(self.get("/demo/week")[0], 404)

    def test_web_view_installed_later_needs_no_restart(self):
        self.config.ui_dir = Path(self.tmp.name) / "hive"
        self.assertIn(b"gittan hive-install", self.get("/")[2])
        _ui(self.tmp.name)
        self.assertEqual(self.get("/")[2], b"<!doctype html><title>hive</title>")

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
        self.assertEqual(self.get("/assets/logo")[0], 404)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("lsof") and shutil.which("ps"), "take-over needs lsof and ps; without them it refuses (TakeOverTests)")
class RealTakeOverTest(unittest.TestCase):
    """Two real `gittan serve` processes: the second replaces the first."""

    def test_second_serve_replaces_the_first(self):
        port = _free_port()
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "GITTAN_HOME": tmp, "HOME": tmp, "GITTAN_HIVE_DOWNLOAD": "0"}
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
