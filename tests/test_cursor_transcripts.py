"""Prompts in Cursor and Grok Build transcripts become events, without their text."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectors.cursor import collect_cursor
from collectors.cursor_transcripts import collect_cursor_transcripts, parse_prompt_time
from core.domain import classify_project
from core.events import make_event
from core.intent_store import apply_intents, unbound_sessions

EET = timezone(timedelta(hours=2))
DAY = (datetime(2026, 8, 5, tzinfo=EET), datetime(2026, 8, 6, tzinfo=EET))
PROFILES = [
    {"name": "Portal", "match_terms": ["kettu-portal"], "tracked_urls": []},
    {"name": "Bakery", "match_terms": ["bakery-site"], "tracked_urls": []},
]


def _classify(text, profiles):
    return classify_project(text, profiles, "Uncategorized")


def _make_event(source, ts, detail, project, anchors=None):
    return make_event(source, ts, detail, project, "Uncategorized", anchors=anchors)


def prompt(clock, text="SECRET PROMPT", zone="UTC+3", day="Wednesday, Aug 5, 2026"):
    return f"<timestamp>{day}, {clock} ({zone})</timestamp>\n<user_query>\n{text}\n</user_query>"


class TranscriptCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.slug = str(self.home / "Work" / "kettu-portal").replace("/", "-").replace("_", "-").strip("-")

    def chat(self, chat_id, *texts, root=".cursor/projects", slug=None, folder=None):
        path = self.home / root / (slug or self.slug) / "agent-transcripts" / (folder or chat_id) / f"{chat_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"role": "user", "message": {"content": [{"type": "text", "text": text}]}} for text in texts]
        rows.append({"role": "assistant", "message": {"content": [{"type": "text", "text": f"ok {prompt('9:09 AM')}"}]}})
        path.write_text("\n".join(map(json.dumps, rows)) + "\nnot json <timestamp> user_query\n", encoding="utf-8")
        return path

    def events(self, **options):
        return collect_cursor_transcripts(PROFILES, *DAY, self.home, EET, _classify, _make_event, "Cursor (agent)", **options)


class PromptTimeTests(unittest.TestCase):
    def test_reads_the_written_time_with_its_zone(self):
        for written, utc in (
            ("Tuesday, May 26, 2026, 7:06 PM (UTC+3)", "2026-05-26 16:06"),
            ("Tuesday, May 26, 2026, 12:06 AM (UTC-3:30)", "2026-05-26 03:36"),
            ("Tuesday, May 26, 2026, 12:06 PM (UTC)", "2026-05-26 12:06"),
            ("Tuesday, May 26, 2026, 12:06 PM", "2026-05-26 10:06"),
            ("Tuesday, September 1, 2026, 9:00 AM (UTC+2)", "2026-09-01 07:00"),
        ):
            found = parse_prompt_time(f"<timestamp>{written}</timestamp>", EET)
            self.assertEqual(found.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"), utc, written)

    def test_anything_else_has_no_time(self):
        for text in ("", "<timestamp>yesterday</timestamp>", "<timestamp>Tuesday, Foo 26, 2026, 7:06 PM</timestamp>"):
            self.assertIsNone(parse_prompt_time(text, EET))


class TranscriptTests(TranscriptCase):
    def test_each_prompt_is_an_event_on_the_folders_project_without_its_text(self):
        self.chat("c1", prompt("10:00 AM"), "no time here user_query", prompt("10:20 AM"))
        events, chats = self.events()
        self.assertEqual([e["timestamp"].astimezone(EET).strftime("%H:%M") for e in events], ["09:00", "09:20"])
        self.assertEqual({e["project"] for e in events}, {"Portal"})
        self.assertEqual(chats, {"c1"})
        self.assertNotIn("SECRET", str(events))
        self.assertNotIn(self.home.name, str(events))

    def test_a_chat_carried_over_to_grok_build_or_forked_counts_once(self):
        self.chat("c1", prompt("10:00 AM"))
        self.chat("c1", prompt("10:00 AM"), prompt("11:00 AM"), root=".grok/agent-host-daemon/projects")
        self.chat("c2", prompt("10:00 AM"), prompt("11:30 AM", "another"))
        self.assertEqual(len(self.events()[0]), 3)

    def test_a_chat_without_a_folder_says_so(self):
        self.chat("c1", prompt("10:00 AM"), slug="empty-window")
        self.assertEqual([(e["detail"], e["project"]) for e in self.events()[0]], [("Chat without a folder", "Uncategorized")])
        [row] = unbound_sessions(self.events()[0], home=self.home)
        self.assertEqual((row["session"], row["label"]), ("cursor-chat:c1", "Chat without a folder"))
        choice = {("session", row["session"]): {"project": "Bakery"}}
        self.assertEqual([e["project"] for e in apply_intents(self.events()[0], intents=choice)[0]], ["Bakery"])

    def test_what_no_person_typed_is_left_out(self):
        self.chat("sub", prompt("10:00 AM"), folder="c1/subagents")
        self.chat("conductor-one-shot-1", prompt("10:10 AM", "a"))
        self.chat("c2", prompt("10:20 AM", "<task-notification>done</task-notification>"))
        self.assertEqual(self.events()[0], [])

    def test_a_prompt_the_logs_already_gave_is_not_added(self):
        self.chat("c1", prompt("10:00 AM"), prompt("10:20 AM", "b"))
        at = datetime(2026, 8, 5, 9, 1, tzinfo=EET)
        same, _ = self.events(logged_events=[_make_event("Cursor (agent)", at, "x", "Portal")])
        other, _ = self.events(logged_events=[_make_event("Cursor (agent)", at, "x", "Bakery")])
        self.assertEqual((len(same), len(other)), (1, 2))

    def test_the_cursor_source_includes_them_without_any_cursor_app(self):
        self.chat("c1", prompt("10:00 AM"), root=".grok/agent-host-daemon/projects")
        events = collect_cursor(PROFILES, *DAY, self.home, EET, _classify, _make_event)
        self.assertEqual([(e["source"], e["project"]) for e in events], [("Cursor (agent)", "Portal")])


if __name__ == "__main__":
    unittest.main()
