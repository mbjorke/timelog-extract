"""Cursor and Grok cloud agents become hours: one event per prompt, no text kept, nothing written there."""

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from unittest import mock

from typer.testing import CliRunner

from collectors.cloud_agents import cloud_agents_enabled, collect_cloud_agents, events_from_history
from core import cloud_agents
from core.bridge_automations import cloud_automations
from core.bridge_reported import BadRequest
from core.cloud_agents import CloudAgentsClient, CloudAgentsError, repo_slug, sync_history
from core.connection_check import handle_connection_check
from core.domain import classify_project
from core.events import make_event
from core.evidence_store import capture_events, replay_into_events
from core.integration_keys import handle_integration_keys
from core.intent_store import apply_intents, unbound_sessions
from core.sources import AI_SOURCES, ATTENDED_SOURCES, CLOUD_AGENTS_SOURCE
from tests.fake_cloud_agents import FakeCloudAgents

SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)
UNTIL = datetime(2026, 11, 30, tzinfo=timezone.utc)
PROFILES = [
    {"name": "Portal", "match_terms": ["example/portal"], "tracked_urls": []},
    {"name": "Bakery", "match_terms": ["bakery"], "tracked_urls": []},
]


def _classify(text, profiles):
    return classify_project(text, profiles, "Uncategorized")


def _make_event(source, ts, detail, project, anchors=None):
    return make_event(source, ts, detail, project, "Uncategorized", anchors=anchors)


class CloudAgentsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.api = FakeCloudAgents()
        env = {k: v for k, v in os.environ.items() if not k.startswith("CURSOR_")}
        for patcher in (
            mock.patch.dict(os.environ, {**env, "GITTAN_HOME": str(self.dir)}, clear=True),
            mock.patch("core.cloud_agents.build_https_opener", return_value=self.api),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def save_key(self, key=None):
        body = {"action": "set", "service": "cursor", "apiToken": key or self.api.key}
        code, answer = handle_integration_keys(body, data_dir=self.dir, lock=Lock())
        self.assertEqual(code, 200, answer)
        return answer

    def sync(self, since=SINCE, **options):
        options.setdefault("force", True)
        return sync_history(self.dir, since, client=CloudAgentsClient(self.api.key), **options)

    def events(self, profiles=PROFILES):
        return events_from_history(list(profiles), SINCE, UNTIL, self.dir, _classify, _make_event)

    def two_agents(self):
        self.api.agent("bc-1", "Fix bakery login")
        self.api.run("bc-1", "2026-11-05T09:00:00Z", ended="2026-11-05T11:00:00Z")
        self.api.run("bc-1", "2026-11-05T11:20:00Z")
        self.api.agent("bc-2", "Plan a new shop", repo="", at="2026-11-06T08:00:00Z")
        self.api.run("bc-2", "2026-11-06T08:00:00Z")


class ReadingTests(CloudAgentsCase):
    def test_each_prompt_is_one_event_at_the_time_it_was_sent(self):
        self.two_agents()
        self.assertTrue(self.sync())
        events = self.events()
        self.assertEqual(
            [e["timestamp"].astimezone(timezone.utc).strftime("%d %H:%M") for e in events],
            ["05 09:00", "05 11:20", "06 08:00"],
        )
        self.assertEqual(events[0]["detail"], "Fix bakery login · example/portal")
        self.assertIn(CLOUD_AGENTS_SOURCE, AI_SOURCES & ATTENDED_SOURCES)

    def test_the_repository_decides_the_project_never_the_name(self):
        self.two_agents()
        self.sync()
        self.assertEqual([e["project"] for e in self.events()], ["Portal", "Portal", "Uncategorized"])

    def test_a_project_bound_to_the_address_is_found(self):
        self.two_agents()
        self.sync()
        bound = [{"name": "Shared", "match_terms": [], "tracked_urls": ["https://github.com/example/portal"]}]
        self.assertEqual([e["project"] for e in self.events(bound)], ["Shared", "Shared", "Uncategorized"])

    def test_an_agent_with_several_repositories_never_guesses_the_customer(self):
        shop, portal = "https://github.com/example/bakery", "https://github.com/example/portal"
        self.api.agent("bc-1", "Coordinator", repo=[shop, portal])
        self.api.run("bc-1", "2026-11-05T09:00:00Z")
        self.api.run("bc-1", "2026-11-05T10:00:00Z")
        self.api.runs["bc-1"][1]["git"] = {"branches": [{"repoUrl": portal, "branch": "x"}]}
        self.sync()
        events = self.events()
        self.assertEqual([e["project"] for e in events], ["Uncategorized", "Portal"])
        self.assertEqual([e["detail"] for e in events], ["Coordinator", "Coordinator · example/portal"])
        same = [{"name": "All", "match_terms": ["example"], "tracked_urls": []}]
        self.assertEqual({e["project"] for e in self.events(same)}, {"All"})

    def test_an_agent_without_a_project_can_be_sorted_by_hand(self):
        self.two_agents()
        self.sync()
        rows = unbound_sessions(self.events(), home=self.dir)
        self.assertEqual([row["session"] for row in rows], ["cloud-agent:bc-2"])

    def test_sorting_one_run_never_moves_those_another_repository_placed(self):
        shop, portal = "https://github.com/example/shop", "https://github.com/example/portal"
        self.api.agent("bc-1", "Coordinator", repo=[shop, portal])
        self.api.run("bc-1", "2026-11-05T09:00:00Z")
        self.api.run("bc-1", "2026-11-05T10:00:00Z")
        self.api.runs["bc-1"][1]["git"] = {"branches": [{"repoUrl": portal, "branch": "x"}]}
        self.sync()
        events = self.events()
        [loose] = unbound_sessions(events, home=self.dir)
        choice = {("session", loose["session"]): {"project": "Bakery"}}
        sorted_events, changed = apply_intents(events, intents=choice)
        self.assertEqual(([e["project"] for e in sorted_events], changed), (["Bakery", "Portal"], 1))

    def test_a_choice_holds_when_the_run_later_names_a_repository_without_a_project(self):
        shop, portal = "https://github.com/example/shop", "https://github.com/example/portal"
        self.api.agent("bc-1", "Coordinator", repo=[shop, portal])
        self.api.run("bc-1", "2026-11-05T09:00:00Z")
        self.sync()
        [loose] = unbound_sessions(self.events(), home=self.dir)
        choice = {("session", loose["session"]): {"project": "Bakery"}}
        self.api.runs["bc-1"][0]["git"] = {"branches": [{"repoUrl": shop, "branch": "x"}]}
        self.api.agents[0]["updatedAt"] = "2026-11-05T09:30:00Z"
        self.sync()
        events, _changed = apply_intents(self.events(), intents=choice)
        self.assertEqual([(e["project"], e["detail"]) for e in events], [("Bakery", "Coordinator · example/shop")])

    def test_answers_are_never_stored_and_the_file_is_private(self):
        self.two_agents()
        self.sync()
        path = cloud_agents.history_path(self.dir)
        self.assertNotIn("SECRET", path.read_text(encoding="utf-8"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_only_reads(self):
        self.two_agents()
        self.sync()
        self.assertEqual({method for method, _path in self.api.requests}, {"GET"})

    def test_a_follow_up_to_an_old_agent_is_found_and_the_rest_is_not_read_again(self):
        for number in range(5):
            self.api.agent(f"bc-{number}", f"Agent {number}", at=f"2026-11-0{number + 2}T08:00:00Z")
            self.api.run(f"bc-{number}", f"2026-11-0{number + 2}T08:00:00Z")
        self.sync()
        self.api.run("bc-0", "2026-11-20T08:00:00Z")
        self.api.requests.clear()
        self.sync()
        self.assertEqual(len(self.events()), 6)
        read = {path for _method, path in self.api.requests} - {"/v1/agents"}
        self.assertEqual(read, {"/v1/agents/bc-0/runs"})

    def test_a_longer_period_reads_further_back(self):
        self.api.agent("bc-1", "Long lived", at="2026-09-01T08:00:00Z")
        for at in ("2026-09-01", "2026-09-02", "2026-09-03", "2026-10-01", "2026-11-05", "2026-11-06"):
            self.api.run("bc-1", f"{at}T08:00:00Z")
        self.sync()
        self.sync(datetime(2026, 8, 1, tzinfo=timezone.utc))
        summary = cloud_agents.history_summary(self.dir)
        self.assertEqual((summary["agents"], summary["runs"], summary["unread"]), (1, 6, 0))

    def test_an_error_halfway_keeps_what_was_read_and_continues_next_time(self):
        self.two_agents()
        self.api.fail_on = "bc-1/runs"
        with self.assertRaises(CloudAgentsError):
            self.sync()
        self.assertEqual(len(self.events()), 1)
        self.api.fail_on = ""
        self.assertTrue(self.sync(force=False))
        self.assertEqual(len(self.events()), 3)

    def test_the_saved_log_never_adds_a_second_copy(self):
        self.two_agents()
        self.sync()
        store = self.dir / "evidence"
        capture_events(self.events(), base_dir=store)
        self.api.agents[0]["name"] = "Fix the login"  # renamed, so its text differs from the saved copy
        self.api.run("bc-1", "2026-11-05T12:00:00Z")
        self.sync()
        live = self.events()
        self.assertEqual(live[0]["detail"], "Fix the login · example/portal")
        self.assertEqual(replay_into_events(live, SINCE, UNTIL, base_dir=store), (live, 0))

    def test_a_failure_with_many_agents_still_waiting_does_not_hang(self):
        self.api.page_size = 100
        self.many_agents(28)
        self.api.fail_on = "/runs"
        failed = []

        def read():
            try:
                self.sync()
            except CloudAgentsError as exc:
                failed.append(exc)

        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(failed), 1)

    def test_out_of_time_says_there_is_more(self):
        self.two_agents()
        self.assertFalse(self.sync(budget=-1))

    def test_the_repository_is_asked_for_only_when_nothing_else_names_it(self):
        self.two_agents()
        self.sync()
        self.assertEqual({p for _m, p in self.api.requests if not p.endswith("runs")}, {"/v1/agents"})

        self.api.agent("bc-3", "Unnamed", at="2026-11-07T08:00:00Z")
        self.api.run("bc-3", "2026-11-07T08:00:00Z")
        self.api.names_repos = False
        self.sync()
        self.assertIn(("GET", "/v1/agents/bc-3"), self.api.requests)
        self.assertEqual(self.events()[-1]["project"], "Portal")

    def many_agents(self, count=6):
        for number in range(count):
            at = f"2026-11-{number + 2:02d}T08:00:00Z"
            self.api.agent(f"bc-{number}", f"Agent {number}", at=at)
            self.api.run(f"bc-{number}", at)

    def list_requests(self):
        return sum(1 for _method, path in self.api.requests if path == "/v1/agents")

    def test_the_whole_list_is_asked_for_only_now_and_then(self):
        self.many_agents()
        self.sync()
        self.assertEqual(self.list_requests(), 3)
        self.api.requests.clear()
        with mock.patch("core.cloud_agents.FRESH_SECONDS", 0):
            self.sync(force=False)
            self.assertEqual(self.list_requests(), 1)
            self.api.requests.clear()
            with mock.patch("core.cloud_agents.FULL_LIST_SECONDS", 0):
                self.sync(force=False)
            self.assertEqual(self.list_requests(), 3)

    def test_running_out_of_time_keeps_the_newest_and_the_next_report_goes_on(self):
        self.many_agents()
        whole_page, calls = cloud_agents._Sync._read_agents, []

        def one_page(sync, rows):
            if calls:
                raise cloud_agents._OutOfTime
            calls.append(rows)
            whole_page(sync, rows)

        with mock.patch.object(cloud_agents._Sync, "_read_agents", one_page):
            self.assertFalse(self.sync())
        self.assertEqual([e["detail"].split(" · ")[0] for e in self.events()], ["Agent 4", "Agent 5"])
        self.assertTrue(cloud_agents.history_summary(self.dir)["unread"])
        self.assertTrue(self.sync(force=False))
        self.assertEqual(len(self.events()), 6)
        self.assertEqual(cloud_agents.history_summary(self.dir)["unread"], 0)

    def reports_until_done(self, requests, most):
        """Reports with time for only ``requests`` requests each; returns how many it took."""
        for number in range(1, most + 1):
            sync = cloud_agents._Sync(self.dir, SINCE, CloudAgentsClient(self.api.key), None)
            whole, asked = sync.client.get, []

            def limited(path, **query):
                if len(asked) >= requests:
                    raise cloud_agents._OutOfTime
                asked.append(path)
                return whole(path, **query)

            sync.client.get = limited
            if sync.run():
                return number
        self.fail(f"still unread after {most} reports")

    def test_a_list_longer_than_one_report_has_time_for_is_read_in_the_end(self):
        self.many_agents(20)  # ten pages
        with mock.patch("core.cloud_agents.PARALLEL_READS", 1):
            self.assertGreater(self.reports_until_done(5, 12), 3)
        self.assertEqual(len(self.events()), 20)
        self.assertNotIn("list_left", cloud_agents.load_history(self.dir))

    def test_an_agent_with_more_runs_than_one_report_has_time_for_is_read_in_the_end(self):
        self.api.agent("bc-1", "Long lived")
        for minute in range(30):  # fifteen pages
            self.api.run("bc-1", f"2026-11-05T09:{minute:02d}:00Z")
        self.assertGreater(self.reports_until_done(5, 8), 2)
        self.assertEqual(len(self.events()), 30)
        self.assertNotIn("runs_left", cloud_agents.load_history(self.dir)["agents"]["bc-1"])

    def test_what_is_new_while_a_long_list_is_being_read_is_found(self):
        self.many_agents(12)
        with mock.patch("core.cloud_agents.PARALLEL_READS", 1), self.assertRaises(AssertionError):
            self.reports_until_done(5, 1)
        self.api.agent("bc-new", "New", at="2026-11-20T08:00:00Z")
        self.api.run("bc-new", "2026-11-20T08:00:00Z")
        self.assertTrue(self.sync(force=False))
        self.assertEqual(len(self.events()), 13)

    def test_a_place_the_service_forgot_starts_the_list_over(self):
        self.many_agents(12)
        with mock.patch("core.cloud_agents.PARALLEL_READS", 1), self.assertRaises(AssertionError):
            self.reports_until_done(5, 1)
        whole = CloudAgentsClient.get

        def forgot(client, path, **query):
            if query.get("cursor"):
                raise CloudAgentsError("gone", 400)
            return whole(client, path, **query)

        with mock.patch.object(CloudAgentsClient, "get", forgot), self.assertRaises(CloudAgentsError):
            self.sync(force=False)
        self.assertTrue(self.sync(force=False))
        self.assertEqual(len(self.events()), 12)

    def test_what_another_process_read_meanwhile_is_kept(self):
        self.two_agents()
        slow = cloud_agents._Sync(self.dir, SINCE, CloudAgentsClient(self.api.key), None)
        self.sync()
        self.api.agents, self.api.runs = [], {}
        self.api.agent("bc-9", "Later", at="2026-11-09T08:00:00Z")
        self.api.run("bc-9", "2026-11-09T08:00:00Z")
        slow.run()
        self.assertEqual(len(self.events()), 4)

    def test_a_short_period_never_leaves_a_hole_in_what_was_read(self):
        self.api.agent("bc-1", "Long lived")
        for day in range(5, 12):
            self.api.run("bc-1", f"2026-11-{day:02d}T08:00:00Z")
        self.sync()
        for day in range(12, 20):
            self.api.run("bc-1", f"2026-11-{day:02d}T08:00:00Z")
        self.sync(datetime(2026, 11, 19, tzinfo=timezone.utc))
        self.sync()
        self.assertEqual(len(self.events()), 15)

    def test_the_repository_of_a_pushed_branch_saves_a_request(self):
        self.two_agents()
        self.api.names_repos = False
        self.api.runs["bc-1"][0]["git"] = {"branches": [{"repoUrl": "https://github.com/example/portal", "branch": "x"}]}
        self.sync()
        self.assertEqual(self.events()[0]["project"], "Portal")
        self.assertNotIn(("GET", "/v1/agents/bc-1"), self.api.requests)

    def reviewers(self, count=4, gap=7):
        for number in range(count):
            at = f"2026-11-07T10:00:{number * gap:02d}Z"
            self.api.agent(f"bc-review-{number}", f"Security reviewer {number}", at=at)
            self.api.run(f"bc-review-{number}", at)

    def test_agents_a_program_starts_are_not_the_persons_time(self):
        self.two_agents()
        self.reviewers()
        self.sync()
        self.assertEqual(len(self.events()), 3)
        self.assertEqual(cloud_agents.history_summary(self.dir)["automatic"], 4)

    def test_automatic_agents_are_listed_per_project_with_the_time_they_worked(self):
        self.reviewers(count=3)
        self.api.runs["bc-review-0"][0]["updatedAt"] = "2026-11-07T10:05:00Z"
        self.sync()
        config = self.dir / "timelog_projects.json"
        config.write_text(json.dumps({"projects": PROFILES}), encoding="utf-8")
        rows = cloud_automations({"from": "2026-11-07", "to": "2026-11-07"}, config, self.dir)["data"]["runs"]
        self.assertEqual([(r["project"], r["name"], r["seconds"]) for r in rows][0], ("Portal", "Security reviewer 0", 300))
        self.assertEqual(len(rows), 3)
        self.assertEqual(cloud_automations({"from": "2026-11-08", "to": "2026-11-08"}, config, self.dir)["data"]["runs"], [])
        with self.assertRaises(BadRequest):
            cloud_automations({"from": "2026-11-08"}, config, self.dir)

    def test_a_follow_up_to_an_automatic_agent_counts(self):
        self.reviewers()
        self.api.run("bc-review-1", "2026-11-07T10:30:00Z")
        self.sync()
        self.assertEqual([e["detail"] for e in self.events()], ["Security reviewer 1 · example/portal"])

    def test_two_agents_started_together_still_count(self):
        self.reviewers(count=2)
        self.sync()
        self.assertEqual(len(self.events()), 2)

    def test_a_batch_is_recognised_when_its_first_agents_were_already_read(self):
        self.reviewers(count=2)
        self.sync()
        for number in (2, 3):
            at = f"2026-11-07T10:00:{number * 7:02d}Z"
            self.api.agent(f"bc-review-{number}", f"Security reviewer {number}", at=at)
            self.api.run(f"bc-review-{number}", at)
        self.sync()
        self.assertEqual(self.events(), [])

    def test_a_fresh_history_is_not_asked_for_again(self):
        self.two_agents()
        self.sync()
        self.api.requests.clear()
        self.assertTrue(self.sync(force=False))
        self.assertEqual(self.api.requests, [])

    def test_repository_addresses(self):
        for url in ("https://github.com/example/portal", "github.com/example/portal.git", "https://github.com/example/portal/"):
            self.assertEqual(repo_slug(url), "example/portal")
        self.assertEqual(repo_slug(None), "")


class ReportTests(CloudAgentsCase):
    def collect(self):
        return collect_cloud_agents(PROFILES, SINCE, UNTIL, self.dir, _classify, _make_event)

    def test_off_until_a_key_is_saved(self):
        self.assertFalse(cloud_agents_enabled()[0])
        self.save_key()
        self.assertTrue(cloud_agents_enabled()[0])

    def test_the_report_reads_with_the_saved_key(self):
        self.two_agents()
        self.save_key()
        events, note = self.collect()
        self.assertEqual((len(events), note), (3, ""))

    def test_a_refused_key_keeps_the_hours_and_says_why(self):
        self.two_agents()
        self.sync()
        self.save_key("crsr_wrong_key")
        with mock.patch("core.cloud_agents.FRESH_SECONDS", 0):
            events, note = self.collect()
        self.assertEqual(len(events), 3)
        self.assertIn("not accepted", note)
        self.assertNotIn("SECRET", note)


class KeyTests(CloudAgentsCase):
    def check(self):
        return handle_connection_check({"service": "cursor"}, data_dir=self.dir)[1]["data"]

    def test_the_key_is_saved_and_never_answered(self):
        answer = self.save_key()
        self.assertTrue(answer["data"]["cursor"]["configured"])
        self.assertNotIn(self.api.key, str(answer))

    def test_a_key_saved_in_the_web_view_starts_the_first_reading(self):
        from core import local_bridge

        config = mock.Mock(data_dir=self.dir, lock=Lock())
        body = {"action": "set", "service": "cursor", "apiToken": self.api.key}
        with mock.patch.object(local_bridge, "_data_dir", return_value=self.dir), mock.patch(
            "core.cloud_agents.read_in_background"
        ) as start:
            local_bridge.handle("integration-keys", {**body, "action": "show"}, config)
            start.assert_not_called()
            local_bridge.handle("integration-keys", body, config)
        start.assert_called_once()

        self.two_agents()
        done = mock.Mock()
        cloud_agents.read_in_background(self.dir, done, days=3650).join(10)
        done.assert_called_once()
        self.assertEqual(len(self.events()), 3)

    def test_check_tells_a_wrong_key_from_a_plan_without_cloud_agents(self):
        self.assertEqual(self.check()["state"], "missing")
        self.save_key()
        self.assertEqual(self.check()["state"], "ok")
        for refusal, state in (
            ((401, "unauthorized"), "rejected"),
            ((403, "plan_required"), "no_plan"),
            ((429, "rate_limit_exceeded"), "unreachable"),
            ((500, "internal"), "unreachable"),
        ):
            self.api.refuse = refusal
            self.assertEqual(self.check()["state"], state, refusal)

    def test_connect_saves_only_a_working_key_and_does_not_show_it(self):
        from core.cli import app

        self.two_agents()
        bad = CliRunner().invoke(app, ["cloud-agents", "connect"], input="crsr_wrong_key\n")
        self.assertEqual(bad.exit_code, 1)
        self.assertFalse((self.dir / "integrations.json").exists())
        good = CliRunner().invoke(app, ["cloud-agents", "connect", "--days", "3650"], input=self.api.key + "\n")
        self.assertEqual(good.exit_code, 0, good.output)
        self.assertNotIn(self.api.key, good.output)
        self.assertEqual(cloud_agents.history_summary(self.dir)["runs"], 3)


if __name__ == "__main__":
    unittest.main()
