"""Cursor and Grok cloud agents become hours: one event per prompt, no text kept, nothing written there."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from unittest import mock

from typer.testing import CliRunner

from collectors.cloud_agents import cloud_agents_enabled, collect_cloud_agents, events_from_history
from core import cloud_agents
from core.cloud_agents import CloudAgentsClient, CloudAgentsError, repo_slug, sync_history
from core.connection_check import handle_connection_check
from core.domain import classify_project
from core.events import make_event
from core.integration_keys import handle_integration_keys
from core.intent_store import unbound_sessions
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

    def test_an_agent_without_a_project_can_be_sorted_by_hand(self):
        self.two_agents()
        self.sync()
        rows = unbound_sessions(self.events(), home=self.dir)
        self.assertEqual([row["session"] for row in rows], ["cloud-agent:bc-2"])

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
        self.assertEqual(cloud_agents.history_summary(self.dir), {"agents": 1, "runs": 6})

    def test_an_error_halfway_keeps_what_was_read_and_continues_next_time(self):
        self.two_agents()
        self.api.fail_on = "bc-1/runs"
        with self.assertRaises(CloudAgentsError):
            self.sync()
        self.assertEqual(len(self.events()), 1)
        self.api.fail_on = ""
        self.assertTrue(self.sync(force=False))
        self.assertEqual(len(self.events()), 3)

    def test_out_of_time_says_there_is_more(self):
        self.two_agents()
        self.assertFalse(self.sync(budget=-1))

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
