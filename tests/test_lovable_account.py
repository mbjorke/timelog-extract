"""Work in Lovable reaches the report from the person's own account, read-only and without prompt text."""

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

from collectors.lovable_account import collect_lovable_account, events_from_history
from core import bridge_lovable, lovable_account, lovable_history
from core.domain import classify_project
from core.events import make_event
from core.intent_store import apply_intents, record_intent, resolve_intents, unbound_sessions
from core.lovable_account import (
    LovableAuthError,
    LovableClient,
    SignIn,
    disconnect,
    is_connected,
    load_account,
    save_account,
)
from core.mcp_http_client import McpError, McpRefused
from core.sources import (
    AI_SOURCES,
    ATTENDED_SOURCES,
    LOVABLE_ACCOUNT_SOURCE,
    is_presence_signal_source,
)
from tests.fake_lovable import OLD, PORTAL, SHARED, FakeLovable

SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)
UNTIL = datetime(2026, 11, 30, tzinfo=timezone.utc)
ACCOUNT = {
    "access_token": "access-1",
    "refresh_token": "refresh-1",
    "expires_at": 4102444800,
    "client_id": "client-1",
    "token_endpoint": "https://auth.lovable.test/token",
    "user_id": "user-me",
    "name": "Test Person",
    "projects": {},
}


def _classify(text, profiles):
    return classify_project(text, profiles, "Uncategorized")


def _make_event(source, ts, detail, project, anchors=None):
    return make_event(source, ts, detail, project, "Uncategorized", anchors=anchors)


class LovableCase(unittest.TestCase):
    def setUp(self):
        waits = mock.patch("core.lovable_account.RENEWED_ELSEWHERE_SECONDS", 0)
        waits.start()
        self.addCleanup(waits.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.lovable = FakeLovable()

    def connect(self, **changes):
        save_account({**ACCOUNT, **changes}, self.dir)

    def client(self):
        return LovableClient(self.dir, open_url=self.lovable.open)

    def sync(self, since=SINCE, **options):
        options.setdefault("force", True)
        return lovable_history.sync_history(self.dir, since, client=self.client(), **options)

    def events(self, profiles=()):
        return events_from_history(list(profiles), SINCE, UNTIL, self.dir, _classify, _make_event)


class SignInTests(LovableCase):
    def _browser(self, sign_in, **answer):
        """Answer the loopback address like Lovable's redirect in a browser does."""
        query = parse_qs(urlparse(sign_in.url).query)
        self.lovable.challenge = query["code_challenge"][0]
        answer = {"state": query["state"][0], **answer}
        return f"{query['redirect_uri'][0]}?" + "&".join(f"{k}={v}" for k, v in answer.items())

    def _finish(self, sign_in, *addresses):
        statuses = []

        def visit():
            for address in addresses:
                try:
                    with urlopen(address, timeout=10) as resp:
                        statuses.append(resp.status)
                except HTTPError as exc:
                    statuses.append(exc.code)

        thread = threading.Thread(target=visit)
        thread.start()
        try:
            return sign_in.finish(20), statuses
        finally:
            thread.join()

    def test_signs_in_with_read_scopes_only_and_stores_a_private_file(self):
        sign_in = SignIn(self.dir, open_url=self.lovable.open)
        account, statuses = self._finish(sign_in, self._browser(sign_in, code="code-1"))
        self.assertEqual((account["user_id"], statuses), ("user-me", [200]))
        path = self.dir / "lovable.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("person@example.test", path.read_text(encoding="utf-8"))
        self.assertNotIn("write", self.lovable.registered["scope"])
        self.assertNotIn("write", parse_qs(urlparse(sign_in.url).query)["scope"][0])

    def test_another_page_cannot_answer_the_sign_in(self):
        sign_in = SignIn(self.dir, open_url=self.lovable.open)
        good = self._browser(sign_in, code="code-1")
        _account, statuses = self._finish(sign_in, self._browser(sign_in, code="evil", state="guess"), good)
        self.assertEqual(statuses, [404, 200])

    def test_a_declined_sign_in_stores_nothing(self):
        sign_in = SignIn(self.dir, open_url=self.lovable.open)
        with self.assertRaises(LovableAuthError):
            self._finish(sign_in, self._browser(sign_in, error="access_denied"))
        self.assertFalse((self.dir / "lovable.json").exists())

    def test_an_expired_token_is_renewed_once_and_the_new_one_is_kept(self):
        self.connect(expires_at=0)
        self.client().call("list_workspaces", {})
        self.assertEqual(load_account(self.dir)["refresh_token"], "refresh-2")
        self.client().call("list_workspaces", {})
        self.assertEqual(self.lovable.issued, 2)

    def test_a_token_lovable_revoked_early_is_renewed(self):
        self.connect()
        self.lovable.valid = set()
        self.client().call("list_workspaces", {})
        self.assertEqual(load_account(self.dir)["access_token"], "access-2")

    def test_a_dead_sign_in_asks_to_connect_again_without_showing_tokens(self):
        self.connect(expires_at=0, refresh_token="stale-token")
        with self.assertRaises(LovableAuthError) as caught:
            self.client().call("list_workspaces", {})
        self.assertIn("Connect again", str(caught.exception))
        self.assertNotIn("stale-token", str(caught.exception))
        self.assertNotIn("stale-token", (self.dir / "lovable.json").read_text(encoding="utf-8"))
        for _ in range(2):  # every report says it, not only the first
            _events, note = collect_lovable_account([], SINCE, UNTIL, self.dir, _classify, _make_event)
            self.assertIn("Connect again", note)

    def test_a_token_renewed_by_another_gittan_process_is_used_and_not_thrown_away(self):
        self.connect(expires_at=0)
        client = self.client()

        def other_process(_seconds):
            save_account({**ACCOUNT, "access_token": "access-9"}, self.dir)

        self.lovable.refresh = "already-used"
        self.lovable.valid = {"access-9"}
        with mock.patch("core.lovable_account.time.sleep", side_effect=other_process):
            client.call("list_workspaces", {})
        self.assertEqual(load_account(self.dir)["access_token"], "access-9")

    def test_a_report_under_way_never_connects_a_disconnected_account_again(self):
        self.connect(expires_at=0)
        early, during = self.client(), self.client()
        disconnect(self.dir)
        with self.assertRaises(LovableAuthError):
            early.call("list_workspaces", {})
        self.assertFalse(is_connected(self.dir))

        self.connect(expires_at=0)
        renew = lovable_account._token_fields

        def disconnected_meanwhile(*args):
            disconnect(self.dir)
            return renew(*args)

        with mock.patch("core.lovable_account._token_fields", side_effect=disconnected_meanwhile):
            with self.assertRaises(LovableAuthError):
                during.call("list_workspaces", {})
        stored = load_account(self.dir)
        self.assertFalse(stored.get("access_token") or stored.get("refresh_token") or stored.get("expired"))

    def test_a_choice_of_projects_made_during_a_report_is_kept(self):
        self.connect(expires_at=0)
        client = self.client()
        lovable_history.set_project_counts(SHARED, True, self.dir)
        client.call("list_workspaces", {})
        self.assertEqual(load_account(self.dir)["projects"], {SHARED: True})

    def test_plain_json_answers_work_too(self):
        self.lovable.sse = False
        self.connect()
        self.assertEqual(self.client().call("get_me", {})["id"], "user-me")


class HistoryTests(LovableCase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.lovable.prompt(PORTAL, "2026-10-20T10:00:00Z")
        self.lovable.prompt(PORTAL, "2026-11-04T09:00:00Z")
        self.lovable.change(PORTAL, "2026-11-04T09:03:00Z", "Added booking form")
        self.lovable.change(PORTAL, "2026-11-04T09:05:00Z", "Lovable update")
        self.lovable.prompt(PORTAL, "2026-11-04T09:10:00Z")
        self.lovable.change(PORTAL, "2026-11-04T09:30:00Z", "Fixed date picker\n\nlong body")
        self.lovable.change(PORTAL, "2026-11-05T15:00:00Z", "Merge pull request #1", kind="developer_update")
        self.lovable.prompt(SHARED, "2026-11-04T11:00:00Z")

    def test_prompts_become_events_named_after_what_changed(self):
        self.assertTrue(self.sync())
        events = self.events()
        self.assertEqual(
            [(e["timestamp"].strftime("%H:%M"), e["detail"]) for e in events],
            [("09:00", "Customer portal · Added booking form"), ("09:10", "Customer portal · Fixed date picker")],
        )

    def test_prompt_text_and_answers_are_never_stored(self):
        self.sync()
        stored = lovable_history.history_path(self.dir).read_text(encoding="utf-8")
        self.assertNotIn("SECRET", stored)

    def test_only_projects_the_person_owns_count_until_they_say_so(self):
        self.sync()
        self.assertNotIn(SHARED, [args.get("project_id") for _tool, args in self.lovable.calls])
        lovable_history.set_project_counts(SHARED, True, self.dir)
        self.sync()
        self.assertIn("Shared shop · prompt", [e["detail"] for e in self.events()])
        lovable_history.set_project_counts(PORTAL, False, self.dir)
        self.assertEqual({e["detail"] for e in self.events()}, {"Shared shop · prompt"})

    def test_an_unchanged_project_is_not_read_again(self):
        self.sync()
        self.lovable.calls.clear()
        self.sync()
        self.assertEqual(self.lovable.tools_called(), ["list_workspaces", "list_projects"])
        self.lovable.calls.clear()
        lovable_history.sync_history(self.dir, SINCE, client=self.client())
        self.assertEqual(self.lovable.calls, [])

    def test_new_prompts_are_added_without_a_gap(self):
        self.sync()
        for minute in range(10):
            self.lovable.prompt(PORTAL, f"2026-11-06T08:{minute:02d}:00Z")
        self.lovable.projects[0]["last_edited_at"] = "2026-11-06T08:09:00Z"
        self.lovable.fail_after = len(self.lovable.calls) + 4  # Lovable stops answering between two pages
        with self.assertRaises(McpError):
            self.sync()
        self.lovable.fail_after = None
        self.sync()
        self.assertEqual(len(self.events()), 12)

    def sync_as_of_5_november(self):
        self.sync()
        history = lovable_history.load_history(self.dir)
        history["projects"][PORTAL]["titled_to"] = "2026-11-05T16:00:00Z"
        lovable_history._save_history(self.dir, history)

    def test_more_than_one_report_has_time_for_is_read_in_the_end(self):
        self.sync_as_of_5_november()
        for minute in range(30):  # twenty pages of messages and ten of changes
            self.lovable.prompt(PORTAL, f"2026-11-06T08:{minute:02d}:00Z")
            self.lovable.change(PORTAL, f"2026-11-06T08:{minute:02d}:30Z", f"Change {minute}")
        self.lovable.projects[0]["last_edited_at"] = "2026-11-06T08:30:00Z"
        whole = LovableClient.call
        for reports in range(1, 20):
            asked = []

            def limited(client, tool, arguments):
                if len(asked) >= 6:
                    raise lovable_history._OutOfTime
                asked.append(tool)
                return whole(client, tool, arguments)

            with mock.patch.object(LovableClient, "call", limited):
                if self.sync():
                    break
            if reports == 1:  # half a walk is kept aside, or its gap would never be noticed
                self.assertEqual(len(self.events()), 2)
        else:
            self.fail("never finished")
        self.assertGreater(reports, 3)
        details = [e["detail"] for e in self.events()]
        self.assertEqual(len(details), 32)
        self.assertEqual(details[-1], "Customer portal · Change 29")
        self.assertEqual(details[2], "Customer portal · Change 0")
        self.assertFalse({"prompts_left", "changes_left"} & set(lovable_history.load_history(self.dir)["projects"][PORTAL]))

    def test_a_place_lovable_forgot_starts_the_reading_over(self):
        self.sync()
        for minute in range(10):
            self.lovable.prompt(PORTAL, f"2026-11-06T08:{minute:02d}:00Z")
        self.lovable.projects[0]["last_edited_at"] = "2026-11-06T08:09:00Z"
        whole = LovableClient.call

        def forgot(client, tool, arguments):
            if tool == "list_messages" and arguments.get("cursor"):
                raise McpRefused("unknown cursor")
            return whole(client, tool, arguments)

        with mock.patch.object(LovableClient, "call", forgot), self.assertRaises(McpError):
            self.sync()
        self.sync()
        self.assertEqual(len(self.events()), 12)

    def test_a_short_period_never_leaves_changes_without_a_title(self):
        self.sync_as_of_5_november()
        self.lovable.prompt(PORTAL, "2026-11-10T08:00:00Z")
        self.lovable.change(PORTAL, "2026-11-10T08:02:00Z", "Added map")
        for minute in range(8):
            self.lovable.change(PORTAL, f"2026-11-20T08:{minute:02d}:00Z", f"Later {minute}")
        self.lovable.projects[0]["last_edited_at"] = "2026-11-20T08:09:00Z"
        self.sync(datetime(2026, 11, 20, tzinfo=timezone.utc))
        self.assertIn("Added map", self.events()[-1]["detail"])

    def test_an_earlier_period_reads_further_back(self):
        self.sync()
        self.assertEqual(self.lovable.calls.count(("list_edits", {"project_id": PORTAL, "limit": 50})), 1)
        self.sync(datetime(2026, 10, 1, tzinfo=timezone.utc))
        prompts = lovable_history.load_history(self.dir)["projects"][PORTAL]["prompts"]
        self.assertIn("2026-10-20T10:00:00Z", prompts.values())

    def test_a_project_not_touched_in_the_period_is_not_read(self):
        self.sync()
        self.assertNotIn(OLD, [args.get("project_id") for _tool, args in self.lovable.calls])

    def test_running_out_of_time_keeps_what_was_read_and_says_so(self):
        self.assertFalse(self.sync(budget=-1))
        self.assertTrue(self.sync(budget=60))
        self.assertEqual(len(self.events()), 2)

    def test_signing_in_to_a_second_account_keeps_the_first_ones_hours(self):
        self.sync()
        self.lovable.projects = [{**self.lovable.projects[1], "id": OLD, "name": "Second account"}]
        self.lovable.prompt(OLD, "2026-11-04T12:00:00Z")
        self.connect(user_id="user-other")
        self.sync()
        self.assertEqual([e["detail"].split(" · ")[0] for e in self.events()],
                         ["Customer portal", "Customer portal", "Second account"])

    def test_names_reach_the_desktop_traces(self):
        from collectors.lovable_desktop import _account_project_names

        with mock.patch("core.config.gittan_data_dir", return_value=self.dir):
            self.sync()
            self.assertEqual(_account_project_names(Path("/elsewhere"))[SHARED], "Shared shop")


class ReportTests(LovableCase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.lovable.prompt(PORTAL, "2026-11-04T09:00:00Z")
        self.lovable.change(PORTAL, "2026-11-04T09:03:00Z", "Added project-beta logo")
        self.sync()

    def test_an_existing_rule_for_the_lovable_address_places_the_work(self):
        by_address = [
            {"name": "project-alpha", "match_terms": [], "tracked_urls": [f"{PORTAL}.lovableproject.com"]},
            {"name": "project-beta", "match_terms": ["project-beta"]},
        ]
        self.assertEqual([e["project"] for e in self.events(by_address)], ["project-alpha"])

    def test_the_project_name_places_the_work_but_a_change_title_does_not(self):
        self.assertEqual(
            [e["project"] for e in self.events([{"name": "a", "match_terms": ["customer portal"]}])], ["a"]
        )
        self.assertEqual(
            [e["project"] for e in self.events([{"name": "b", "match_terms": ["project-beta"]}])], ["Uncategorized"]
        )

    def test_one_choice_binds_the_whole_lovable_project(self):
        log = self.dir / "intent-capture.jsonl"
        [row] = unbound_sessions(self.events(), path=log)
        self.assertEqual((row["label"], row["session"]), ("Customer portal", f"lovable:{PORTAL}"))
        record_intent(row["session"], "project-alpha", path=log)
        self.lovable.prompt(PORTAL, "2026-11-07T09:00:00Z")
        self.lovable.projects[0]["last_edited_at"] = "2026-11-07T09:00:00Z"
        self.sync()
        events, _changed = apply_intents(self.events(), intents=resolve_intents(path=log))
        self.assertEqual([e["project"] for e in events], ["project-alpha"] * 2)

    def test_a_prompt_is_attended_work_and_not_a_presence_signal(self):
        self.assertIn(LOVABLE_ACCOUNT_SOURCE, AI_SOURCES)
        self.assertIn(LOVABLE_ACCOUNT_SOURCE, ATTENDED_SOURCES)
        self.assertFalse(is_presence_signal_source(LOVABLE_ACCOUNT_SOURCE))

    def test_without_contact_the_stored_hours_stay_and_the_status_says_why(self):
        with mock.patch("collectors.lovable_account.sync_history", side_effect=McpError("HTTP 503")):
            events, note = collect_lovable_account([], SINCE, UNTIL, self.dir, _classify, _make_event)
        self.assertEqual(len(events), 1)
        self.assertIn("HTTP 503", note)

    def test_disconnecting_forgets_the_tokens_and_keeps_the_hours(self):
        self.assertTrue(lovable_account.disconnect(self.dir))
        self.assertNotIn("access-1", (self.dir / "lovable.json").read_text(encoding="utf-8"))
        events, note = collect_lovable_account([], SINCE, UNTIL, self.dir, _classify, _make_event)
        self.assertEqual((len(events), note), (1, ""))


class BridgeTests(LovableCase):
    def call(self, body):
        return bridge_lovable.handle_lovable_account(body, data_dir=self.dir, lock=threading.Lock())

    def test_connect_from_hive_then_projects_show_and_no_answer_holds_a_token(self):
        self.lovable.projects[0]["last_edited_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        opener = mock.Mock(open=self.lovable.open)
        with mock.patch("core.lovable_account.build_https_opener", return_value=opener):
            code, answer = self.call({"action": "connect"})
            self.assertEqual((code, answer["ok"], answer["data"]["connecting"]), (200, True, True))
            query = parse_qs(urlparse(answer["data"]["url"]).query)
            self.lovable.challenge = query["code_challenge"][0]
            again = self.call({"action": "connect"})[1]["data"]["url"]
            self.assertEqual(again, answer["data"]["url"])
            urlopen(f"{query['redirect_uri'][0]}?state={query['state'][0]}&code=code-1", timeout=10).close()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                data = self.call({"action": "show"})[1]["data"]
                if not data["connecting"] and not data["reading"]:
                    break
                time.sleep(0.05)
        self.assertEqual((data["connected"], data["name"], data["error"]), (True, "Test Person", ""))
        self.assertEqual({row["name"]: row["counts"] for row in data["projects"]},
                         {"Customer portal": True, "Shared shop": False, "Old site": True})
        self.assertNotIn("access-", json.dumps(data))
        self.assertNotIn("refresh-", json.dumps(data))

    def test_refuses_unknown_projects_and_actions(self):
        self.connect()
        for body in ({"action": "count", "project": "nope", "counts": True}, {"action": "count"}, {"action": "x"}):
            self.assertEqual(self.call(body)[0], 400, body)

    def test_clear_disconnects(self):
        self.connect()
        self.assertFalse(self.call({"action": "clear"})[1]["data"]["connected"])


if __name__ == "__main__":
    unittest.main()
