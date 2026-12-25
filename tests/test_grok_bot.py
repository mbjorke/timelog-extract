"""The person's own messages in Grok Bot become events; nobody else's do, and no text is kept."""

import base64
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from collectors import grok_bot
from collectors.grok_bot import APP_STORE, collect_grok_bot, grok_bot_enabled, history_path
from core.domain import classify_project
from core.events import make_event
from core.intent_store import unbound_sessions
from core.sources import ATTENDED_SOURCES, GROK_BOT_SOURCE

START = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
SPAN = (START - timedelta(days=30), START + timedelta(days=30))
PROFILES = [
    {"name": "Portal", "match_terms": ["example/portal"], "tracked_urls": []},
    {"name": "Bakery", "match_terms": ["example/bakery"], "tracked_urls": []},
]


def _classify(text, profiles):
    return classify_project(text, profiles, "Uncategorized")


def _make_event(source, ts, detail, project, anchors=None):
    return make_event(source, ts, detail, project, "Uncategorized", anchors=anchors)


class GrokBotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.data = Path(tmp.name) / "home", Path(tmp.name) / "data"
        (self.home / APP_STORE).mkdir(parents=True)
        self.data.mkdir()
        patcher = mock.patch.dict(os.environ, {"GITTAN_HOME": str(self.data)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.write("roster.last-roster", {"bots": [{"id": "bot-1", "name": "Helper"}]})

    def write(self, key, value):
        name = base64.b32encode(f"sand.client.slice.account.a1.{key}".encode()).decode().rstrip("=").lower()
        path = self.home / APP_STORE / f"{name}.blob"
        path.write_text(json.dumps({"value": value}), encoding="utf-8")
        return path

    def messages(self, *entries, bot="bot-1"):
        rows = []
        for number, (minutes, extra) in enumerate(entries):
            at = int((START + timedelta(minutes=minutes)).timestamp() * 1000)
            row = {"kind": "message", "id": f"m{minutes}-{number}", "role": "user", "content": "SECRET", "timestampMs": at}
            rows.append({**row, **extra})
        return self.write(f"transcript.replicas.{bot}", {"entries": rows})

    def events(self):
        return collect_grok_bot(PROFILES, *SPAN, self.home, self.data, _classify, _make_event)[0]

    def test_only_what_the_person_wrote_counts(self):
        self.messages(
            (0, {}),
            (5, {"fromAgent": {"kind": "cloud-agent"}}),
            (6, {"cloudAgentWake": {"source": "github"}}),
            (7, {"role": "assistant"}),
            (8, {"kind": "send-message"}),
            (9, {"channel": "voice:1"}),
        )
        events = self.events()
        self.assertEqual([e["timestamp"] for e in events], [START, START + timedelta(minutes=9)])
        self.assertEqual({e["detail"] for e in events}, {"Helper"})
        self.assertIn(GROK_BOT_SOURCE, ATTENDED_SOURCES)

    def test_messages_the_app_has_dropped_are_kept_and_never_their_text(self):
        self.messages((0, {}), (5, {}))
        self.events()
        self.messages((60, {}))
        self.assertEqual(len(self.events()), 3)
        path = history_path(self.data)
        self.assertNotIn("SECRET", path.read_text(encoding="utf-8"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_history_that_cannot_be_read_is_never_written_over(self):
        self.messages((0, {}), (5, {}))
        self.events()
        path = history_path(self.data)
        path.chmod(0o644)
        before = path.read_bytes()
        self.messages((60, {"content": "https://github.com/example/portal/pull/4"}))
        events, note = collect_grok_bot(PROFILES, *SPAN, self.home, self.data, _classify, _make_event)
        self.assertEqual((len(events), path.read_bytes()), (1, before))
        self.assertIn("chmod 600", note)
        # A link in what is missing could lead elsewhere, so nobody guesses or is asked.
        self.assertEqual(events[0]["project"], "Uncategorized")
        with mock.patch("core.config.gittan_data_dir", return_value=self.data):
            self.assertEqual(grok_bot.grok_bot_events(PROFILES, *SPAN, home=self.home), ([], note))
        path.chmod(0o600)
        self.assertEqual(len(self.events()), 3)

    def test_a_day_goes_to_a_project_only_when_its_links_agree(self):
        portal = {"content": "see https://github.com/example/portal/pull/4 and https://github.com/settings/tokens."}
        bakery = {"content": "and github.com/example/bakery.git"}
        day = 24 * 60
        other = {"content": "https://github.com/someone/not-set-up"}
        self.messages(
            (0, portal), (5, {}), (day, portal), (day + 5, bakery), (2 * day, {}), (3 * day, portal), (3 * day + 5, other)
        )
        projects = [e["project"] for e in self.events()]
        self.assertEqual(projects, ["Portal"] * 2 + ["Uncategorized"] * 5)
        self.assertEqual(len(unbound_sessions(self.events(), home=self.home)), 3)

    def test_a_project_bound_to_the_address_is_found(self):
        self.messages((0, {"content": "https://github.com/example/shared-repo/pull/4"}))
        bound = [{"name": "Kettu", "match_terms": [], "tracked_urls": ["https://github.com/example/shared-repo"]}]
        events, _note = collect_grok_bot(bound, *SPAN, self.home, self.data, _classify, _make_event)
        self.assertEqual([e["project"] for e in events], ["Kettu"])

    def test_a_folder_that_cannot_be_written_to_is_still_read(self):
        self.messages((0, {}))
        self.assertEqual(len(self.events()), 1)
        path = grok_bot.history_path(self.data)
        before = path.read_text(encoding="utf-8")
        lock = path.parent / ".lock"
        lock.unlink()
        lock.mkdir()  # cannot be opened, whoever runs the test
        _events, note = collect_grok_bot(PROFILES, *SPAN, self.home, self.data, _classify, _make_event)
        self.assertEqual(note, "")  # nothing new to save
        self.messages((60, {}))
        events, note = collect_grok_bot(PROFILES, *SPAN, self.home, self.data, _classify, _make_event)
        self.assertEqual(len(events), 2)
        self.assertIn("could not be saved", note)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        lock.rmdir()
        with mock.patch("fcntl.flock", side_effect=OSError):
            events, note = collect_grok_bot(PROFILES, *SPAN, self.home, self.data, _classify, _make_event)
        self.assertEqual((len(events), path.read_text(encoding="utf-8")), (2, before))
        self.assertIn("could not be saved", note)

    def test_reports_at_the_same_time_never_lose_each_others_messages(self):
        self.messages((0, {}))
        real, second = grok_bot.read_app, []

        def slow(home):
            seen = real(home)
            if not second:  # while the first report merges, the app moves on and another begins
                self.messages((60, {}))
                second.append(threading.Thread(target=self.events))
                second[0].start()
                second[0].join(0.2)
            return seen

        with mock.patch("collectors.grok_bot.read_app", side_effect=slow):
            self.events()
            second[0].join(10)
        self.messages((120, {}))
        self.assertEqual(len(self.events()), 3)

    def test_a_file_being_written_and_an_unknown_one_are_passed_over(self):
        self.messages((0, {}))
        broken = self.messages((0, {}), bot="bot-2")
        broken.write_text('{"value": ', encoding="utf-8")
        (self.home / APP_STORE / "other!.blob").write_text("[]", encoding="utf-8")
        self.assertEqual(len(self.events()), 1)

    def test_off_without_the_app(self):
        self.assertTrue(grok_bot_enabled(self.home, self.data)[0])
        self.assertFalse(grok_bot_enabled(self.data, self.data)[0])


if __name__ == "__main__":
    unittest.main()
