"""Jira and Toggl keys saved from hive: ~/.gittan/integrations.json."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest import mock

from core.integration_keys import handle_integration_keys, stored_value

SAMPLE_VALUE = "tok_" + "x" * 30


class IntegrationKeysTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("JIRA_", "TOGGL_", "SLACK_"))}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, body):
        return handle_integration_keys(body, data_dir=self.dir, lock=Lock())

    def test_saves_privately_and_never_answers_with_the_secret(self):
        code, answer = self.call(
            {"action": "set", "service": "jira", "baseUrl": "https://team.atlassian.net/", "email": "a@b.fi", "apiToken": SAMPLE_VALUE}
        )
        self.assertEqual(code, 200, answer)
        path = self.dir / "integrations.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn(SAMPLE_VALUE, json.dumps(answer))
        jira = answer["data"]["jira"]
        self.assertTrue(jira["configured"])
        self.assertEqual(jira["base_url"], "https://team.atlassian.net")
        self.assertEqual(jira["stored"], ["api_token", "base_url", "email"])
        self.assertFalse(answer["data"]["toggl"]["configured"])

    def test_slack_user_token_counts_as_configured_from_env(self):
        with mock.patch.dict(os.environ, {"SLACK_USER_TOKEN": SAMPLE_VALUE}, clear=False):
            _code, answer = self.call({"action": "show"})
        slack = answer["data"]["slack"]
        self.assertTrue(slack["configured"])
        self.assertEqual(slack["fromEnv"], ["api_token"])
        self.assertEqual(slack["missing"], [])
        self.assertNotIn(SAMPLE_VALUE, json.dumps(answer))

    def test_services_are_kept_apart_and_clear_removes_one(self):
        self.call({"action": "set", "service": "toggl", "apiToken": SAMPLE_VALUE, "workspaceId": 42})
        self.call({"action": "set", "service": "jira", "baseUrl": "https://t.atlassian.net", "email": "a@b.fi", "apiToken": SAMPLE_VALUE})
        _code, answer = self.call({"action": "clear", "service": "jira"})
        self.assertFalse(answer["data"]["jira"]["configured"])
        self.assertTrue(answer["data"]["toggl"]["configured"])
        self.assertEqual(answer["data"]["toggl"]["workspace_id"], "42")

    def test_bad_values_are_refused_without_echoing_them(self):
        for body in (
            {"action": "set", "service": "jira", "baseUrl": "http://plain.example"},
            {"action": "set", "service": "toggl", "workspaceId": "abc"},
            {"action": "set", "service": "toggl", "apiToken": "has spaces in it"},
            {"action": "set", "service": "toggl", "email": "a@b.fi"},
            {"action": "set", "service": "briox", "apiToken": SAMPLE_VALUE},
        ):
            code, answer = self.call(body)
            self.assertEqual(code, 400, body)
            self.assertNotIn("has spaces", json.dumps(answer))

    def test_never_overwrites_a_store_it_refused_to_read(self):
        path = self.dir / "integrations.json"
        # A fixed fixture text (a fake value), as if another tool had written the file.
        path.write_text('{"toggl": {"api_token": "%s", "workspace_id": "1"}}' % SAMPLE_VALUE, encoding="utf-8")
        path.chmod(0o644)
        code, _answer = self.call({"action": "set", "service": "jira", "email": "a@b.fi"})
        self.assertEqual(code, 400)
        self.assertIn(SAMPLE_VALUE, path.read_text(encoding="utf-8"))

    def test_collectors_read_the_store_after_the_environment(self):
        from collectors.jira import resolve_jira_credentials
        from collectors.toggl import resolve_toggl_credentials

        self.call({"action": "set", "service": "jira", "baseUrl": "https://t.atlassian.net", "email": "a@b.fi", "apiToken": SAMPLE_VALUE})
        self.call({"action": "set", "service": "toggl", "apiToken": SAMPLE_VALUE, "workspaceId": "7"})
        with mock.patch("core.integration_keys.store_path", return_value=self.dir / "integrations.json"):
            self.assertEqual(stored_value("toggl", "workspace_id"), "7")
            jira = resolve_jira_credentials(SimpleNamespace())
            self.assertEqual(jira.email, "a@b.fi")
            toggl = resolve_toggl_credentials(SimpleNamespace())
            self.assertEqual(toggl.workspace_id, 7)
            with mock.patch.dict(os.environ, {"JIRA_EMAIL": "env@b.fi"}):
                self.assertEqual(resolve_jira_credentials(SimpleNamespace()).email, "env@b.fi")


    def test_server_refuses_key_changes_from_other_local_pages(self):
        import http.client
        import threading

        from core.local_bridge import BridgeConfig, make_server

        config = BridgeConfig(port=0, projects_config=self.dir / "p.json", data_dir=self.dir)
        server = make_server(config)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(body, origin, route="integration-keys"):
            conn = http.client.HTTPConnection("127.0.0.1", config.port, timeout=10)
            conn.request("POST", f"/__gittan/{route}", body=json.dumps(body), headers={
                "Host": f"127.0.0.1:{config.port}", "Origin": origin, "Content-Type": "application/json"})
            res = conn.getresponse()
            res.read()
            conn.close()
            return res.status

        other = "http://127.0.0.1:5173"
        own = f"http://127.0.0.1:{config.port}"
        body = {"action": "set", "service": "toggl", "apiToken": SAMPLE_VALUE}
        self.assertEqual(post(body, other), 403)
        self.assertEqual(post({"action": "clear", "service": "toggl"}, other), 403)
        for action in ("set", "clear"):
            self.assertEqual(post({"action": action, "login": "a"}, other, "github-accounts"), 403)
        self.assertEqual(post({"action": "show"}, other, "github-accounts"), 200)
        self.assertEqual(post({"action": "show"}, other), 200)
        self.assertEqual(post(body, own), 200)


if __name__ == "__main__":
    unittest.main()
