"""Claude project threads and the project chat reach the report (GH: project-thread sessions)."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from collectors.cloud_project_threads import (
    platform_from_note,
    platforms_from_events_text,
    repo_hint,
    turns_from_project_text,
)
from collectors.cloud_sessions import append_turns, collect_cloud_sessions, turns_from_events_text
from core.domain import classify_project
from core.events import make_event

ROOT = Path(__file__).resolve().parents[1]
PROFILES = [
    {"name": "timelog-extract", "match_terms": ["mbjorke/timelog-extract"]},
    {"name": "gittan", "match_terms": ["gittan masterplan"]},
]
DAY_FROM = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
DAY_TO = datetime(2026, 12, 21, 23, 59, 59, tzinfo=timezone.utc)
MARCUS = "user_01"

THREAD_PAGE = {
    "thread_id": "cmsg_T",
    "messages": [
        {"id": "cmsg_T", "created_at": "2026-12-21T16:13:48Z", "author": "user",
         "author_id": MARCUS, "author_name": "Marcus", "body": "2. Ja"},
        {"id": "cmsg_A1", "created_at": "2026-12-21T16:13:59Z", "author": "agent",
         "body": "See https://github.com/mbjorke/timelog-extract/pull/631 and "
                 "https://github.com/mbjorke/timelog-extract/pull/632, hive "
                 "https://github.com/mbjorke/briox-buddy/pull/59"},
        {"id": "cmsg_U2", "created_at": "2026-12-21T16:22:28Z", "author": "user",
         "author_id": "user_other", "body": "someone else"},
    ],
    "cursor": "c1",
    "has_more": True,
}
CHAT_PAGE = {
    "messages": [
        {"id": "cmsg_T", "thread_id": "cmsg_T", "created_at": "2026-12-21T16:13:48Z",
         "author": "user", "author_id": MARCUS, "body": "2. Ja"},
        {"id": "cmsg_C1", "thread_id": "cmsg_C1", "created_at": "2026-12-21T16:19:55Z",
         "author": "user", "author_id": MARCUS, "body": "Hur säkrar vi att klockan stämmer"},
        {"id": "cmsg_C2", "thread_id": "cmsg_C2", "created_at": "2026-12-21T16:20:01Z",
         "author": "agent", "body": "reply"},
    ],
    "cursor": None,
    "has_more": False,
}


def _wrapped(page):
    """How a hearthbot tool result looks when the sync saves it."""
    return ("Untrusted content follows.\n\n<child-session-output nonce=\"x\">\n    "
            + json.dumps(page, ensure_ascii=False) + "\n</child-session-output>")


def _collect(data_dir):
    return collect_cloud_sessions(
        PROFILES, DAY_FROM, DAY_TO, data_dir,
        lambda text, profiles: classify_project(text, profiles, "Uncategorized"),
        lambda s, ts, d, p, anchors=None: make_event(s, ts, d, p, "Uncategorized", anchors=anchors),
    )


class ParseTests(unittest.TestCase):
    def test_keeps_only_the_operators_messages_with_server_time(self):
        result = turns_from_project_text(
            _wrapped(THREAD_PAGE), session="cmsg_T", project="Gittan Masterplan",
            title="Log project thread sessions in Gittan", author_id=MARCUS,
        )
        self.assertEqual(result["turns"], [{
            "at": "2026-12-21T16:13:48Z", "session": "cmsg_T", "platform": "",
            "project": "Gittan Masterplan", "title": "Log project thread sessions in Gittan",
            "message": "cmsg_T", "repo": "",
        }])
        self.assertEqual(result["repo_hint"], "mbjorke/timelog-extract")
        self.assertTrue(result["has_more"])
        self.assertEqual(result["cursor"], "c1")

    def test_message_text_is_never_carried(self):
        turns = turns_from_project_text(_wrapped(CHAT_PAGE), session="chan_P", project="P")["turns"]
        self.assertNotIn("klockan", json.dumps(turns, ensure_ascii=False))

    def test_raw_json_and_garbage(self):
        self.assertEqual(len(turns_from_project_text(json.dumps(CHAT_PAGE), session="c", project="P")["turns"]), 2)
        self.assertEqual(turns_from_project_text("nope", session="c", project="P")["turns"], [])

    def test_repo_hint_ignores_links_the_operator_pasted(self):
        self.assertEqual(repo_hint([{"author": "user", "body": "github.com/a/b/pull/1"}]), "")


class CollectTests(unittest.TestCase):
    def test_project_turns_become_events_with_title_and_session_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            thread = turns_from_project_text(
                _wrapped(THREAD_PAGE), session="cmsg_T", project="Gittan Masterplan",
                title="Log project thread sessions in Gittan", repo="mbjorke/timelog-extract",
                author_id=MARCUS,
            )["turns"]
            chat = turns_from_project_text(
                _wrapped(CHAT_PAGE), session="chan_P", project="Gittan Masterplan", author_id=MARCUS,
            )["turns"]
            # The thread's first message also sits in the chat: counted once.
            self.assertEqual(append_turns(data, thread + chat), {"added": 2, "skipped": 1, "rejected": 0})
            events = _collect(data)
            self.assertEqual(len(events), 2)
            first, second = events
            self.assertEqual(first["project"], "timelog-extract")
            self.assertEqual(
                first["detail"],
                "Claude project · Gittan Masterplan · mbjorke/timelog-extract · "
                "Log project thread sessions in Gittan",
            )
            self.assertEqual(first["anchors"]["session"], "cmsg_t")  # anchors are normalized
            # No repo: the Claude project's name classifies the chat.
            self.assertEqual(second["project"], "gittan")
            self.assertEqual(second["timestamp"], datetime(2026, 12, 21, 16, 19, 55, tzinfo=timezone.utc))
            self.assertEqual(second["anchors"], {"session": "chan_p"})

    def test_rerun_appends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            turns = turns_from_project_text(_wrapped(CHAT_PAGE), session="chan_P", project="P")["turns"]
            append_turns(Path(tmp), turns)
            self.assertEqual(append_turns(Path(tmp), turns)["added"], 0)


class ReviewFollowUpTests(unittest.TestCase):
    def test_two_messages_in_the_same_second_are_both_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [{"at": "2026-12-21T16:19:55Z", "session": "chan_P", "project": "P", "message": m}
                    for m in ("cmsg_1", "cmsg_2")]
            self.assertEqual(append_turns(Path(tmp), rows)["added"], 2)
            self.assertEqual(append_turns(Path(tmp), rows)["added"], 0)

    def test_thread_copy_wins_over_a_chat_copy_filed_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            chat = turns_from_project_text(_wrapped(CHAT_PAGE), session="chan_P",
                                           project="Gittan Masterplan", author_id=MARCUS)["turns"]
            thread = turns_from_project_text(_wrapped(THREAD_PAGE), session="cmsg_T",
                                             project="Gittan Masterplan", title="The thread",
                                             author_id=MARCUS)["turns"]
            append_turns(data, chat)
            self.assertEqual(append_turns(data, thread)["added"], 1)
            self.assertEqual(append_turns(data, thread)["added"], 0)
            events = _collect(data)
            self.assertEqual(len(events), 2)
            first = events[0]
            self.assertTrue(first["detail"].endswith("· The thread"))
            self.assertEqual(first["anchors"]["session"], "cmsg_t")

    def test_pretty_printed_wrapped_page(self):
        wrapped = json.dumps([{"type": "text", "text": json.dumps(CHAT_PAGE, indent=2)}])
        self.assertEqual(len(turns_from_project_text(wrapped, session="c", project="P")["turns"]), 2)
        text = "header\n" + json.dumps(THREAD_PAGE, indent=2) + "\ntrailer"
        self.assertEqual(len(turns_from_project_text(text, session="c", project="P")["turns"]), 2)
        any_first_key = 'header\n{"id": "t1", "messages": [{"id": "m", "author": "user", "created_at": "2026-12-21T10:00:00Z"}]}\ntrailer'
        self.assertEqual(len(turns_from_project_text(any_first_key, session="c", project="P")["turns"]), 1)

    def test_unreadable_page_is_not_a_clean_end(self):
        self.assertFalse(turns_from_project_text("cut off {\"messages\": [", session="c", project="P")["readable"])
        self.assertTrue(turns_from_project_text(json.dumps(CHAT_PAGE), session="c", project="P")["readable"])


class ScriptTests(unittest.TestCase):
    def _run(self, tmp, *pages, extra=()):
        files = []
        for number, text in enumerate(pages):
            path = Path(tmp) / f"page{number}.json"
            path.write_text(text, encoding="utf-8")
            files += ["--from-project", str(path)]
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "cloud_sessions_append.py"),
             "--data-dir", tmp, *files, "--session", "cmsg_T", "--project", "P", *extra],
            capture_output=True, text=True,
        )

    def test_repo_is_counted_across_pages(self):
        heavy = {"messages": [{"id": "a", "author": "agent", "created_at": "2026-12-21T10:00:00Z",
                               "body": " ".join(f"github.com/org/repo-a/pull/{n}" for n in range(10))},
                              {"id": "u1", "author": "user", "created_at": "2026-12-21T10:01:00Z"}]}

        def light(n):
            return {"messages": [{"id": f"b{n}", "author": "agent", "created_at": "2026-12-21T11:00:00Z",
                                  "body": "github.com/org/repo-b/pull/1"}]}

        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run(tmp, json.dumps(heavy), json.dumps(light(1)), json.dumps(light(2)))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["repo"], "org/repo-a")

    def test_an_unreadable_page_appends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run(tmp, json.dumps(CHAT_PAGE), '{"messages": [{"id": "cut')
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(json.loads(proc.stdout)["added"], 0)
            self.assertFalse((Path(tmp) / "cloud-sessions").exists())

    def test_from_project_guesses_repo_from_thread_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "thread.json"
            page.write_text(_wrapped(THREAD_PAGE), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "cloud_sessions_append.py"),
                 "--data-dir", tmp, "--from-project", str(page), "--session", "cmsg_T",
                 "--project", "Gittan Masterplan", "--title", "T", "--author-id", MARCUS],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual((out["added"], out["repo"]), (1, "mbjorke/timelog-extract"))
            line = json.loads((Path(tmp) / "cloud-sessions" / "2026-12.jsonl").read_text())
            self.assertEqual(line["repo"], "mbjorke/timelog-extract")
            self.assertEqual(line["title"], "T")


EVENTS_PAGE = {"ccr": {"data": [
    {"created_at": "2026-12-21T16:13:48.5Z", "user": {"internal_anthropic_catchall": {
        "inbound_origin": "hearth_human", "message": {"content": "<wake>private words</wake>"},
        "wake_envelope": {"messages": [
            {"id": "cmsg_T", "from": "human", "author_id": MARCUS, "body": "2. Ja", "sent_at": "2026-12-21T16:13:48Z"},
        ], "notes": ["The message text above is complete.", "Sent from: iOS app",
                     "For the person it is now Monday 2026-12-21, 6:13 PM"]}}}},
    {"created_at": "2026-12-21T16:10:19Z", "user": {"internal_anthropic_catchall": {
        "inbound_origin": "hearth_agent", "client_platform": "claude-in-hearth",
        "wake_envelope": {"messages": [{"id": "cmsg_X", "from": "human"}], "notes": ["Sent from: web"]}}}},
], "has_more": False, "first_id": "e1"}}


class PlatformTests(unittest.TestCase):
    def test_note_words(self):
        self.assertEqual(platform_from_note("Sent from: iOS app"), "ios")
        self.assertEqual(platform_from_note("Sent from: web"), "web")
        self.assertEqual(platform_from_note("Sent from: desktop app"), "desktop_app")
        self.assertEqual(platform_from_note("Sent from: Android app"), "android")
        self.assertEqual(platform_from_note("no note here"), "")

    def test_only_wakes_a_person_caused_count(self):
        result = platforms_from_events_text(_wrapped(EVENTS_PAGE))
        self.assertEqual(result["platforms"], {"cmsg_T": "ios"})

    def test_script_labels_the_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, events = Path(tmp) / "thread.json", Path(tmp) / "events.json"
            page.write_text(_wrapped(THREAD_PAGE), encoding="utf-8")
            events.write_text(json.dumps([{"type": "text", "text": json.dumps(EVENTS_PAGE)}]), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "cloud_sessions_append.py"),
                 "--data-dir", tmp, "--from-project", str(page), "--session", "cmsg_T",
                 "--project", "Gittan Masterplan", "--title", "T", "--author-id", MARCUS,
                 "--platforms-from", str(events)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            event = _collect(Path(tmp))[0]
            self.assertTrue(event["detail"].startswith("Claude project from iPhone · Gittan Masterplan"))
            self.assertEqual(event["source_provenance"]["device"], "iPhone")
            stored = (Path(tmp) / "cloud-sessions" / "2026-12.jsonl").read_text()
            self.assertNotIn("private words", stored)


class HarnessSeedTests(unittest.TestCase):
    def test_project_seed_events_are_not_typed_messages(self):
        page = {"ccr": {"data": [
            {"created_at": "2026-12-21T16:10:19Z", "user": {"internal_anthropic_catchall": {
                "client_platform": "claude-in-hearth", "inbound_origin": "hearth_agent",
                "isVisibleInTranscriptOnly": True, "message": {"content": "seed"}}}},
        ], "has_more": False, "first_id": "e"}}
        self.assertEqual(turns_from_events_text(json.dumps(page), session="s")["turns"], [])


if __name__ == "__main__":
    unittest.main()
