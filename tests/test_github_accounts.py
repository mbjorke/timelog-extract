"""Several GitHub accounts, each with its own token, and checking that saved keys work.

Synthetic values only; every network call is mocked.
"""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from http.client import IncompleteRead
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import core.runtime_collectors as runtime
from collectors import github as gh, jira, toggl
from core.connection_check import handle_connection_check
from core.github_accounts import handle_github_accounts, stored_token
from core.integration_keys import handle_integration_keys

OWN = "tok_own_" + "x" * 20
CUSTOMER = "tok_customer_" + "x" * 20
T0 = datetime(2026, 12, 14, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 15, tzinfo=timezone.utc)


def http_error(code: int, headers: dict | None = None) -> HTTPError:
    return HTTPError("https://x.test", code, "no", headers or {}, io.BytesIO(b""))


class FakeWeb:
    """Answers by path; records which token asked for what."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls: list[tuple[str, str]] = []

    def __call__(self, req, timeout=0):
        path = req.full_url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        token = (req.get_header("Authorization") or "").removeprefix("Bearer ")
        self.calls.append((path, token))
        answer = self.answers[path]
        answer = answer(token) if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())


def push(event_id: str, repo: str) -> dict:
    return {"id": event_id, "type": "PushEvent", "created_at": "2026-12-14T10:00:00Z",
            "repo": {"name": repo}, "payload": {"ref": "refs/heads/main"}}


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "JIRA_", "TOGGL_", "NOCFO_"))}
        env["GITTAN_HOME"] = str(self.dir)
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def accounts(self, **body):
        return handle_github_accounts(body, data_dir=self.dir, lock=Lock())


class GithubAccountStoreTests(HomeCase):
    def test_saves_two_accounts_privately_and_never_answers_with_a_token(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        code, answer = self.accounts(action="set", login="@sara-kund", apiToken=CUSTOMER)
        self.assertEqual(code, 200, answer)
        self.assertEqual([(a["login"], a["hasToken"]) for a in answer["data"]["accounts"]], [("sara-dev", True), ("sara-kund", True)])
        self.assertNotIn("tok_", json.dumps(answer))
        self.assertEqual(stat.S_IMODE((self.dir / "github.json").stat().st_mode), 0o600)
        self.assertEqual(stored_token("SARA-kund"), CUSTOMER)

    def test_same_login_is_one_account_and_keeps_its_token(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        _code, answer = self.accounts(action="set", login="Sara-Dev")
        self.assertEqual(len(answer["data"]["accounts"]), 1)
        self.assertEqual(stored_token("sara-dev"), OWN)

    def test_clear_removes_one_account_then_the_file(self):
        self.accounts(action="set", login="a", apiToken=OWN)
        self.accounts(action="set", login="b", apiToken=CUSTOMER)
        self.accounts(action="clear", login="A")
        self.assertEqual((stored_token("a"), stored_token("b")), ("", CUSTOMER))
        self.accounts(action="clear", login="b")
        self.assertFalse((self.dir / "github.json").exists())

    def test_bad_input_is_refused_without_echo(self):
        for body in ({"login": "a b"}, {"login": "a/../b"}, {"login": ""}, {"login": "a", "apiToken": "has spaces in it"}, {"login": "a", "apiToken": 1}):
            code, answer = self.accounts(action="set", **body)
            self.assertEqual(code, 400, body)
            self.assertNotIn("has spaces", json.dumps(answer))
        self.assertEqual(self.accounts(action="nope")[0], 400)

    def test_an_untrusted_file_is_not_read_or_replaced(self):
        path = self.dir / "github.json"
        path.write_text(json.dumps({"accounts": [{"login": "a", "api_token": OWN}]}), encoding="utf-8")
        path.chmod(0o644)
        self.assertEqual(stored_token("a"), "")
        self.assertEqual(self.accounts(action="set", login="b")[0], 400)
        self.assertIn(OWN, path.read_text(encoding="utf-8"))

    def test_environment_and_saved_logins_are_read_together(self):
        self.accounts(action="set", login="sara-kund", apiToken=CUSTOMER)
        with patch.dict(os.environ, {"GITHUB_USER": "sara-dev,Sara-Kund"}):
            self.assertEqual(gh.resolve_github_usernames(SimpleNamespace(github_user=None)), ["sara-dev", "Sara-Kund"])
            self.assertEqual(gh.resolve_github_usernames(SimpleNamespace(github_user="other")), ["other"])
            _code, answer = self.accounts(action="show")
        self.assertEqual([(a["login"], a["fromEnv"]) for a in answer["data"]["accounts"]], [("sara-kund", False), ("sara-dev", True)])


class GithubCollectTests(HomeCase):
    def run_source(self, web):
        """Through the pipeline, which is where the report's source status is made."""
        from core.pipeline import _run_collector

        return _run_collector(SimpleNamespace(collector=lambda *_a: self.collect(web, raw=True), reason=""), [], T0, T1)

    def collect(self, web, token=None, raw=False):
        fake = SimpleNamespace(
            cli_args=SimpleNamespace(github_user=None), github=gh, github_token=token,
            classify_project=lambda text, profiles: "P",
            make_event=lambda source, ts, detail, project: {"source": source, "timestamp": ts, "detail": detail, "project": project},
        )
        with patch.object(gh, "urlopen", web):
            events = runtime.RuntimeCollectors.collect_github(fake, [], T0, T1)
        return events if raw else [e["detail"] for e in events]

    def test_each_account_asks_with_its_own_token(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        self.accounts(action="set", login="sara-kund", apiToken=CUSTOMER)
        web = FakeWeb({"users/sara-dev/events": [push("1", "sara/site")], "users/sara-kund/events": [push("2", "kund/private-app")]})
        self.assertEqual(self.collect(web), ["push to sara/site (ref main)", "push to kund/private-app (ref main)"])
        self.assertEqual(web.calls, [("users/sara-dev/events", OWN), ("users/sara-kund/events", CUSTOMER)])

    def test_without_a_token_only_public_events_are_asked_for(self):
        self.accounts(action="set", login="sara-dev")
        web = FakeWeb({"users/sara-dev/events/public": [push("1", "sara/site")]})
        self.assertEqual(len(self.collect(web)), 1)

    def test_a_token_without_the_permission_still_gives_public_events(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        web = FakeWeb({"users/sara-dev/events": http_error(403), "users/sara-dev/events/public": [push("1", "sara/site")]})
        self.assertEqual(len(self.collect(web)), 1)

    def test_one_expired_token_does_not_hide_the_other_account(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        self.accounts(action="set", login="sara-kund", apiToken=CUSTOMER)
        web = FakeWeb({"users/sara-dev/events": http_error(401), "users/sara-kund/events": [push("2", "kund/app")]})
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(self.collect(web), ["push to kund/app (ref main)"])
            events, status = self.run_source(web)
        self.assertNotIn("tok_", str(logs.output))
        self.assertTrue(status["enabled"])
        self.assertEqual(len(events), 1)
        self.assertIn("GitHub account skipped, sara-dev", status["reason"])
        web.answers["users/sara-kund/events"] = http_error(401)
        with self.assertRaises(RuntimeError):
            self.collect(web)

    def test_a_lost_connection_costs_only_its_own_account(self):
        self.accounts(action="set", login="sara-dev", apiToken=OWN)
        self.accounts(action="set", login="sara-kund", apiToken=CUSTOMER)
        for lost in (TimeoutError("timed out"), ConnectionResetError("reset"), IncompleteRead(b"[")):
            web = FakeWeb({"users/sara-dev/events": [push("1", "sara/site")], "users/sara-kund/events": lost})
            with self.subTest(type(lost).__name__), self.assertLogs(level="WARNING"):
                events, status = self.run_source(web)
                self.assertEqual([e["detail"] for e in events], ["push to sara/site (ref main)"])
                self.assertIn("GitHub account skipped, sara-kund", status["reason"])


class ConnectionCheckTests(HomeCase):
    def check(self, module=None, web=None, **body):
        if module is None:
            code, answer = handle_connection_check(body, data_dir=self.dir)
        else:
            with patch.object(module, "urlopen", web):
                code, answer = handle_connection_check(body, data_dir=self.dir)
        self.assertEqual(code, 200, answer)
        self.assertNotIn("tok_", json.dumps(answer))
        return answer["data"]["state"]

    def test_nothing_saved(self):
        with patch("core.nocfo_client.nocfo_cli_config_path", return_value=self.dir / "none.json"):
            self.assertEqual([self.check(service=s) for s in ("nocfo", "jira", "toggl")], ["missing"] * 3)
        self.assertEqual(handle_connection_check({"service": "briox"}, data_dir=self.dir)[0], 400)
        self.assertEqual(handle_connection_check({"service": "github"}, data_dir=self.dir)[0], 400)

    def test_nocfo(self):
        from core.nocfo_client import NocfoHttpError

        env = {"NOCFO_API_TOKEN": "tok_n", "NOCFO_BUSINESS": "biz"}
        cases = [({"id": 1}, "ok"), (NocfoHttpError("x", 401), "rejected"), (NocfoHttpError("x", 404), "not_found"),
                 (NocfoHttpError("x", 503), "unreachable"), (RuntimeError("no network"), "unreachable")]
        for answer, state in cases:
            effect = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
            with patch.dict(os.environ, env), patch("core.nocfo_client.verify_business_access", **effect):
                self.assertEqual(self.check(service="nocfo"), state)

    def test_jira(self):
        handle_integration_keys({"action": "set", "service": "jira", "baseUrl": "https://t.atlassian.net", "email": "a@b.fi", "apiToken": OWN}, data_dir=self.dir, lock=Lock())
        for answer, state in (({}, "ok"), (http_error(401), "rejected"), (http_error(404), "not_found"), (URLError("dns"), "unreachable"), (TimeoutError(), "unreachable")):
            self.assertEqual(self.check(jira, FakeWeb({"rest/api/3/myself": answer}), service="jira"), state)

    def test_toggl_tells_a_wrong_workspace_from_a_wrong_token(self):
        handle_integration_keys({"action": "set", "service": "toggl", "apiToken": OWN, "workspaceId": "42"}, data_dir=self.dir, lock=Lock())
        for me, workspace, state in (({}, {}, "ok"), (http_error(403), {}, "rejected"), ({}, http_error(403), "not_found"), ({}, http_error(500), "unreachable")):
            web = FakeWeb({"api/v9/me": me, "api/v9/workspaces/42": workspace})
            self.assertEqual(self.check(toggl, web, service="toggl"), state)

    def test_github_names_a_token_of_another_login(self):
        self.accounts(action="set", login="sara-kund", apiToken=OWN)
        events = "users/sara-kund/events"
        for refused, state in ((http_error(403), "no_private_access"), (http_error(403, {"X-RateLimit-Remaining": "0"}), "unreachable")):
            self.assertEqual(self.check(gh, FakeWeb({"user": {"login": "sara-kund"}, events: refused}), service="github", login="sara-kund"), state)
        for answer, state in (({"login": "Sara-Kund"}, "ok"), ({"login": "sara-dev"}, "other_account"), (http_error(401), "rejected"),
                              (http_error(403, {"X-RateLimit-Remaining": "0"}), "unreachable")):
            self.assertEqual(self.check(gh, FakeWeb({"user": answer, events: []}), service="github", login="sara-kund"), state)

    def test_github_without_a_token_only_looks_the_user_up(self):
        self.accounts(action="set", login="sara-dev")
        self.assertEqual(self.check(gh, FakeWeb({"users/sara-dev": {}}), service="github", login="sara-dev"), "public_only")
        with patch.dict(os.environ, {"GITHUB_TOKEN": "tok_shared"}):
            shared = {"user": {"login": "someone"}, "users/sara-dev": {}, "users/sara-dev/events": []}
            self.assertEqual(self.check(gh, FakeWeb(shared), service="github", login="sara-dev"), "public_only")
            self.assertEqual(self.check(gh, FakeWeb({**shared, "user": {"login": "sara-dev"}}), service="github", login="sara-dev"), "ok")
            self.assertEqual(self.check(gh, FakeWeb({**shared, "user": http_error(401)}), service="github", login="sara-dev"), "rejected")
        self.assertEqual(self.check(gh, FakeWeb({"users/sara-dev": http_error(404)}), service="github", login="sara-dev"), "not_found")


if __name__ == "__main__":
    unittest.main()
