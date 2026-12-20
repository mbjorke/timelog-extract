"""Gittan's NoCFO key store and its bridge route (onboarding UX walk: no place to enter keys)."""

import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.nocfo_client import inspect_nocfo_credentials
from core.nocfo_store import (
    StoreError,
    credentials_status,
    handle_nocfo_credentials,
    nocfo_store_path,
    save_credentials,
)

TOKEN = "nocfo_test_token_abcdef123456"


class NocfoStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.path = nocfo_store_path(self.data_dir)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("NOCFO_API_TOKEN", "NOCFO_BUSINESS", "NOCFO_BASE_URL"):
            os.environ.pop(name, None)
        self.no_cli = self.data_dir / "no-nocfo-cli.json"

    def _inspect(self):
        return inspect_nocfo_credentials(config_path=self.no_cli, gittan_store_path=self.path)

    def test_saved_keys_are_used_and_file_is_private(self):
        save_credentials(self.path, api_token=TOKEN, business="3476444-7")
        status = self._inspect()
        self.assertIsNotNone(status.credentials)
        self.assertEqual(status.token_source, "gittan")
        self.assertEqual(status.credentials.business, "3476444-7")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_env_still_wins_over_the_store(self):
        save_credentials(self.path, api_token=TOKEN, business="biz-a")
        with mock.patch.dict(os.environ, {"NOCFO_API_TOKEN": "env_token_123456789", "NOCFO_BUSINESS": "biz-env"}):
            status = self._inspect()
        self.assertEqual(status.token_source, "env")
        self.assertEqual(status.credentials.business, "biz-env")

    def test_saving_one_value_keeps_the_other(self):
        save_credentials(self.path, api_token=TOKEN)
        save_credentials(self.path, business="biz-b")
        stored = json.loads(self.path.read_text())
        self.assertEqual(stored, {"api_token": TOKEN, "business": "biz-b"})

    @unittest.skipUnless(os.name == "posix", "file modes")
    def test_a_store_we_refused_to_read_is_not_overwritten(self):
        self.path.write_text(json.dumps({"api_token": TOKEN, "business": "biz-a"}))
        os.chmod(self.path, 0o644)
        with self.assertRaises(StoreError):
            save_credentials(self.path, business="biz-b")
        self.assertEqual(json.loads(self.path.read_text())["api_token"], TOKEN)

    def test_bad_values_are_refused_without_echoing_them(self):
        with self.assertRaises(StoreError) as ctx:
            save_credentials(self.path, api_token="has spaces in it")
        self.assertNotIn("has spaces", str(ctx.exception))
        with self.assertRaises(StoreError):
            save_credentials(self.path, business="../etc")
        self.assertFalse(self.path.exists())

    def test_status_never_contains_the_token(self):
        save_credentials(self.path, api_token=TOKEN, business="3476444-7")
        with mock.patch("core.nocfo_client.nocfo_cli_config_path", return_value=self.no_cli):
            data = credentials_status(self.path)
        self.assertTrue(data["configured"])
        self.assertTrue(data["storedToken"])
        self.assertEqual(data["storedBusinessHint"], "…4-7")
        self.assertNotIn(TOKEN, json.dumps(data))
        self.assertNotIn("3476444", json.dumps(data))


class BridgeRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)
        self.lock = threading.Lock()
        patcher = mock.patch("core.nocfo_client.nocfo_cli_config_path", return_value=self.data_dir / "none.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NOCFO_API_TOKEN", None)
        os.environ.pop("NOCFO_BUSINESS", None)

    def call(self, body):
        return handle_nocfo_credentials(body, data_dir=self.data_dir, lock=self.lock)

    def test_show_set_clear(self):
        status, body = self.call({"action": "show"})
        self.assertEqual(status, 200)
        self.assertFalse(body["data"]["configured"])
        self.assertEqual(body["data"]["missing"], ["NOCFO_API_TOKEN", "NOCFO_BUSINESS"])
        status, body = self.call({"action": "set", "apiToken": TOKEN, "business": "biz-c"})
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["configured"])
        self.assertEqual(body["data"]["tokenSource"], "gittan")
        self.assertNotIn(TOKEN, json.dumps(body))
        status, body = self.call({"action": "clear"})
        self.assertFalse(body["data"]["configured"])

    def test_clear_failure_is_reported(self):
        saved = []
        with mock.patch("core.nocfo_store.clear_credentials", side_effect=PermissionError(13, "Permission denied")):
            status, body = handle_nocfo_credentials(
                {"action": "clear"}, data_dir=self.data_dir, lock=self.lock, on_saved=lambda: saved.append(1)
            )
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(saved, [])

    def test_rejects_bad_requests(self):
        self.assertEqual(self.call({"action": "set"})[0], 400)
        self.assertEqual(self.call({"action": "set", "apiToken": 123})[0], 400)
        self.assertEqual(self.call({"action": "set", "apiToken": "short"})[0], 400)
        self.assertEqual(self.call({"action": "nope"})[0], 400)

    def test_route_is_wired(self):
        from core.local_bridge import BridgeConfig, handle

        config = BridgeConfig(port=0, projects_config=self.data_dir / "p.json", data_dir=self.data_dir)
        status, body = handle("nocfo-credentials", {"action": "show"}, config)
        self.assertEqual(status, 200)
        self.assertIn("configured", body["data"])


    def test_only_hive_origin_may_change_keys(self):
        from core.local_bridge import credential_origin_allowed

        allowed = frozenset({"https://hive.example"})
        self.assertTrue(credential_origin_allowed(None, allowed, 8787))
        self.assertTrue(credential_origin_allowed("http://127.0.0.1:8787", allowed, 8787))
        self.assertTrue(credential_origin_allowed("http://localhost:8787", allowed, 8787))
        self.assertTrue(credential_origin_allowed("https://hive.example", allowed, 8787))
        self.assertFalse(credential_origin_allowed("http://127.0.0.1:5173", allowed, 8787))
        self.assertFalse(credential_origin_allowed("http://localhost", allowed, 8787))
        self.assertFalse(credential_origin_allowed("https://evil.example", allowed, 8787))

    def test_server_refuses_key_changes_from_other_local_pages(self):
        import http.client

        from core.local_bridge import BridgeConfig, make_server

        config = BridgeConfig(port=0, projects_config=self.data_dir / "p.json", data_dir=self.data_dir)
        server = make_server(config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(body, origin):
            conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
            conn.request("POST", "/__gittan/nocfo-credentials", body=json.dumps(body), headers={
                "Host": f"127.0.0.1:{config.port}", "Origin": origin, "Content-Type": "application/json"})
            res = conn.getresponse()
            res.read()
            conn.close()
            return res.status

        other = "http://127.0.0.1:5173"
        own = f"http://127.0.0.1:{config.port}"
        self.assertEqual(post({"action": "set", "apiToken": TOKEN}, other), 403)
        self.assertEqual(post({"action": "clear"}, other), 403)
        self.assertEqual(post({"action": "show"}, other), 200)
        self.assertEqual(post({"action": "set", "apiToken": TOKEN}, own), 200)


if __name__ == "__main__":
    unittest.main()
