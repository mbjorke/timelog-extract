"""The serve token: only the person running gittan serve can use its data routes."""

import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from core.local_bridge import BridgeConfig, make_server
from core.serve_token import (
    load_or_create_token,
    token_ok,
    token_path,
    url_with_token,
    write_launcher,
)

PROJECTS = {"projects": []}


class TokenFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_created_private_and_stable(self):
        first = load_or_create_token(self.dir)
        self.assertGreaterEqual(len(first), 32)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(token_path(self.dir).stat().st_mode), 0o600)
        self.assertEqual(load_or_create_token(self.dir), first)

    @unittest.skipUnless(os.name == "posix", "file modes")
    def test_a_readable_token_file_is_replaced(self):
        token_path(self.dir).write_text("x" * 40)
        os.chmod(token_path(self.dir), 0o644)
        fresh = load_or_create_token(self.dir)
        self.assertNotEqual(fresh, "x" * 40)
        self.assertEqual(stat.S_IMODE(token_path(self.dir).stat().st_mode), 0o600)

    def test_compare_and_url(self):
        self.assertTrue(token_ok(None, None))
        self.assertTrue(token_ok("abc", "abc"))
        self.assertFalse(token_ok("abc", None))
        self.assertFalse(token_ok("abc", "abd"))
        self.assertEqual(url_with_token("http://127.0.0.1:8787", "t0k"), "http://127.0.0.1:8787/#gittan-token=t0k")

    def test_launcher_is_private_and_forwards_to_the_token_link(self):
        link = url_with_token("http://127.0.0.1:8787", "t" * 43)
        path = write_launcher(self.dir, link)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        page = path.read_text(encoding="utf-8")
        self.assertIn(json.dumps(link), page)
        self.assertIn("http-equiv=\"refresh\"", page)
        # What the browser launcher sees: a file path, never the token.
        self.assertNotIn("t" * 43, path.as_uri())

    def test_launcher_replaces_a_planted_link(self):
        target = self.dir / "elsewhere.html"
        target.write_text("keep", encoding="utf-8")
        (self.dir / "open-hive.html").symlink_to(target)
        path = write_launcher(self.dir, "http://127.0.0.1:8787/#gittan-token=x")
        self.assertFalse(path.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")


class ServerTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        (home / "timelog_projects.json").write_text(json.dumps(PROJECTS), encoding="utf-8")
        self.token = "t" * 43
        self.config = BridgeConfig(
            port=0, projects_config=home / "timelog_projects.json", data_dir=home, token=self.token
        )
        self.server = make_server(self.config)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, route, token=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.config.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.config.port}"}
        if token is not None:
            headers["X-Gittan-Token"] = token
        raw = None
        if method == "POST":
            raw = json.dumps(body or {})
            headers["Content-Type"] = "application/json"
        conn.request(method, f"/__gittan/{route}", body=raw, headers=headers)
        res = conn.getresponse()
        data = res.read()
        out_headers = dict(res.getheaders())
        conn.close()
        return res.status, out_headers, (json.loads(data) if data else None)

    def test_data_routes_need_the_token(self):
        status, _, body = self.call("POST", "billing")
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "token_required")
        self.assertEqual(self.call("POST", "billing", token="wrong")[0], 401)
        self.assertEqual(self.call("GET", "doctor")[0], 401)
        self.assertEqual(self.call("POST", "billing", token=self.token)[0], 200)

    def test_health_answers_and_says_whether_the_token_matched(self):
        status, _, body = self.call("POST", "health")
        self.assertEqual(status, 200)
        self.assertTrue(body["tokenRequired"])
        self.assertFalse(body["tokenOk"])
        _, _, body = self.call("POST", "health", token=self.token)
        self.assertTrue(body["tokenOk"])
        self.assertNotIn(self.token, json.dumps(body))

    def test_preflight_allows_the_token_header(self):
        status, headers, _ = self.call("OPTIONS", "billing")
        self.assertEqual(status, 204)
        self.assertIn("X-Gittan-Token", headers.get("Access-Control-Allow-Headers", ""))


if __name__ == "__main__":
    unittest.main()
