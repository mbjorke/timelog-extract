"""Claude Code cloud sessions (phone / web) reach the report as a local source."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from collectors.cloud_sessions import (
    SOURCE,
    append_turns,
    cloud_sessions_summary,
    collect_cloud_sessions,
    turns_from_events_text,
)
from core.domain import classify_project
from core.events import make_event
from core.sources import AI_SOURCES, ATTENDED_SOURCES, DIRECT_WORK_EVIDENCE, get_source_role

ROOT = Path(__file__).resolve().parents[1]
PROFILES = [{"name": "timelog-extract", "match_terms": ["mbjorke/timelog-extract"]}]
DAY_FROM = datetime(2026, 10, 24, 0, 0, tzinfo=timezone.utc)
DAY_TO = datetime(2026, 10, 24, 23, 59, 59, tzinfo=timezone.utc)


def _classify(text, profiles):
    return classify_project(text, profiles, "Uncategorized")


def _make_event(source, ts, detail, project, anchors=None):
    return make_event(source, ts, detail, project, "Uncategorized", anchors=anchors)


def _collect(data_dir, dt_from=DAY_FROM, dt_to=DAY_TO):
    return collect_cloud_sessions(PROFILES, dt_from, dt_to, data_dir, _classify, _make_event)


def _write(data_dir, name, rows):
    d = Path(data_dir) / "cloud-sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


TURN = {"at": "2026-10-24T16:23:18Z", "session": "session_A", "platform": "ios",
        "repo": "mbjorke/timelog-extract"}


class CollectTests(unittest.TestCase):
    def test_missing_directory_yields_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(_collect(Path(tmp)), [])

    def test_a_phone_turn_becomes_an_attributed_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "2026-10.jsonl", [TURN])
            events = _collect(Path(tmp))
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event["source"], SOURCE)
            self.assertEqual(event["project"], "timelog-extract")
            self.assertEqual(event["timestamp"], datetime(2026, 10, 24, 16, 23, 18, tzinfo=timezone.utc))
            self.assertEqual(event["detail"], "Claude Code session from iPhone · mbjorke/timelog-extract")
            self.assertEqual(event["source_provenance"]["device"], "iPhone")

    def test_window_is_respected(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "2026-10.jsonl", [TURN, {**TURN, "at": "2026-10-25T08:00:00Z"}])
            self.assertEqual(len(_collect(Path(tmp))), 1)

    def test_duplicates_and_junk_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "a.jsonl", [TURN, TURN, {"at": "not a time"}, {"session": "x"}])
            d = Path(tmp) / "cloud-sessions"
            with (d / "a.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{broken\n[1,2]\n")
            self.assertEqual(len(_collect(Path(tmp))), 1)

    def test_no_repo_is_uncategorized_and_says_where_from(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "2026-10.jsonl", [{**TURN, "repo": "", "platform": "web"}])
            event = _collect(Path(tmp))[0]
            self.assertEqual(event["project"], "Uncategorized")
            self.assertEqual(event["detail"], "Claude Code session from web")

    def test_message_text_and_titles_never_reach_the_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "2026-10.jsonl", [{**TURN, "title": "secret customer", "text": "hello"}])
            detail = _collect(Path(tmp))[0]["detail"]
            self.assertNotIn("secret", detail)
            self.assertNotIn("hello", detail)


class SourcePolicyTests(unittest.TestCase):
    def test_role_and_attendance(self):
        self.assertEqual(get_source_role(SOURCE), DIRECT_WORK_EVIDENCE)
        self.assertIn(SOURCE, AI_SOURCES)
        self.assertIn(SOURCE, ATTENDED_SOURCES)


class AppendTests(unittest.TestCase):
    def test_append_is_idempotent_and_month_filed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            rows = [TURN, {**TURN, "at": "2026-11-02T09:00:00+02:00", "session": "session_B"}]
            self.assertEqual(append_turns(data, rows), {"added": 2, "skipped": 0, "rejected": 0})
            self.assertEqual(append_turns(data, rows), {"added": 0, "skipped": 2, "rejected": 0})
            files = sorted(p.name for p in (data / "cloud-sessions").iterdir())
            self.assertEqual(files, ["2026-10.jsonl", "2026-11.jsonl"])
            nov = json.loads((data / "cloud-sessions" / "2026-11.jsonl").read_text().strip())
            self.assertEqual(nov["at"], "2026-11-02T07:00:00Z")

    def test_append_rejects_rows_without_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = append_turns(Path(tmp), [{"session": "x"}, "nope"])
            self.assertEqual(result["rejected"], 2)
            self.assertFalse((Path(tmp) / "cloud-sessions").exists())

    def test_script_reads_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "cloud_sessions_append.py"), "-", "--data-dir", tmp],
                input=json.dumps(TURN) + "\nnot json\n", capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["added"], 1)
            self.assertIn("line 2", proc.stderr)
            self.assertEqual(len(_collect(Path(tmp))), 1)

    def test_summary_for_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(cloud_sessions_summary(Path(tmp))["present"])
            append_turns(Path(tmp), [TURN])
            summary = cloud_sessions_summary(Path(tmp))
            self.assertEqual(summary["turns"], 1)
            self.assertEqual(summary["latest"], datetime(2026, 10, 24, 16, 23, 18, tzinfo=timezone.utc))


PAGE = {"ccr": {"data": [
    {"created_at": "2026-10-24T15:45:40.49Z", "user": {"internal_anthropic_catchall": {
        "client_platform": "ios", "message": {"content": "private words", "role": "user"}}}},
    {"created_at": "2026-10-24T15:45:44.07Z", "user": {"internal_anthropic_catchall": {
        "message": {"content": [{"type": "tool_result", "content": "x"}]}}}},
], "has_more": True, "first_id": "evt_1"}}


class EventsPageTests(unittest.TestCase):
    def test_raw_page(self):
        result = turns_from_events_text(json.dumps(PAGE), session="s1", repo="o/r")
        self.assertEqual(result["has_more"], True)
        self.assertEqual(result["first_id"], "evt_1")
        self.assertEqual(result["turns"], [
            {"at": "2026-10-24T15:45:40.49Z", "session": "s1", "platform": "ios", "repo": "o/r"}
        ])

    def test_wrapped_tool_result_page(self):
        wrapped = json.dumps([{"type": "text", "text": "<other-session>\n    " + json.dumps(PAGE) + "\n</other-session>"}])
        self.assertEqual(len(turns_from_events_text(wrapped, session="s1")["turns"]), 1)

    def test_text_around_page(self):
        text = "header line\n" + json.dumps(PAGE) + "\ntrailer"
        self.assertEqual(len(turns_from_events_text(text, session="s1")["turns"]), 1)

    def test_garbage_yields_nothing(self):
        self.assertEqual(turns_from_events_text("nope", session="s1")["turns"], [])

    def test_message_text_is_not_carried(self):
        turn = turns_from_events_text(json.dumps(PAGE), session="s1")["turns"][0]
        self.assertNotIn("private words", json.dumps(turn))


if __name__ == "__main__":
    unittest.main()
