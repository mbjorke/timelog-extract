"""`/__gittan/intent`: list unattributed chat sessions and bind them from the web view."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core.intent_store import read_intents
from core.local_bridge import BridgeConfig, handle
from core.runtime_collectors import NotedEvents

PROJECTS = {
    "projects": [
        {"name": "project-alpha", "customer": "Client A", "match_terms": ["alpha"]},
        {"name": "internal", "match_terms": ["gittan"]},
    ]
}


def _event(session: str, label: str, minutes_ago: int, project: str = "Uncategorized") -> dict:
    return {
        "source": "Claude Desktop",
        "timestamp": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        "detail": label,
        "project": project,
        "anchors": {"session": session, "label": label},
    }


class IntentBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "timelog_projects.json").write_text(json.dumps(PROJECTS), encoding="utf-8")
        self.env = patch.dict(os.environ, {"GITTAN_HOME": str(self.home)})
        self.env.start()
        self.seen: list = []

        def collector(profiles, dt_from, dt_to):
            self.seen.append((dt_from, dt_to))
            return [
                _event("abc-1", "Draft a quote", 90),
                _event("abc-1", "Draft a quote", 30),
                _event("def-2", "Alpha login bug", 10, project="project-alpha"),
            ]

        self.config = BridgeConfig(
            port=0,
            projects_config=self.home / "timelog_projects.json",
            data_dir=self.home,
            intent_collector=collector,
        )

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_show_lists_only_unattributed_sessions(self):
        status, body = handle("intent", {"action": "show", "from": "2026-12-01", "to": "2026-12-07"}, self.config)
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["projects"], ["project-alpha", "internal"])
        self.assertEqual([s["session"] for s in data["sessions"]], ["abc-1"])
        row = data["sessions"][0]
        self.assertEqual(row["label"], "Draft a quote")
        self.assertEqual(row["events"], 2)
        self.assertEqual(row["spanMinutes"], 60)
        self.assertEqual((data["from"], data["to"]), ("2026-12-01", "2026-12-07"))

    def test_a_source_that_could_not_be_read_is_told(self):
        body = {"action": "show"}
        self.assertNotIn("note", handle("intent", body, self.config)[1]["data"])
        noted = replace(self.config, intent_collector=lambda *_a: NotedEvents([_event("a", "x", 5)], "Not saved."))
        data = handle("intent", body, noted)[1]["data"]
        self.assertEqual((data["note"], len(data["sessions"])), ("Not saved.", 1))

    def test_bind_then_the_session_leaves_the_queue(self):
        status, body = handle(
            "intent", {"action": "set", "bindings": [{"session": "ABC-1", "project": "project-alpha"}]}, self.config
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["data"]["bound"], [{"session": "abc-1", "project": "project-alpha"}])
        records = read_intents(path=self.home / "intent-capture.jsonl")
        self.assertEqual(records[0]["via"], "hive")
        _status, body = handle("intent", {"action": "show"}, self.config)
        self.assertEqual(body["data"]["sessions"], [])

    def test_an_unknown_project_writes_nothing(self):
        status, body = handle(
            "intent",
            {"action": "set", "bindings": [
                {"session": "abc-1", "project": "project-alpha"},
                {"session": "x-9", "project": "phantom"},
            ]},
            self.config,
        )
        self.assertEqual(status, 400)
        self.assertIn("phantom", body["error"])
        self.assertFalse((self.home / "intent-capture.jsonl").exists())

    def test_only_a_past_to_gives_the_week_ending_there(self):
        status, body = handle("intent", {"action": "show", "to": "2026-01-10"}, self.config)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["data"]["from"], body["data"]["to"]), ("2026-01-04", "2026-01-10"))
        dt_from, dt_to = self.seen[-1]
        self.assertLess(dt_from, dt_to)

    def test_bad_requests(self):
        for body in (
            {"action": "nope"},
            {"action": "show", "from": "12/01/2026"},
            {"action": "show", "from": "2026-12-08", "to": "2026-12-01"},
            {"action": "set", "bindings": []},
            {"action": "set", "bindings": [{"session": "-rf", "project": "internal"}]},
        ):
            status, _ = handle("intent", body, self.config)
            self.assertEqual(status, 400, body)


if __name__ == "__main__":
    unittest.main()
