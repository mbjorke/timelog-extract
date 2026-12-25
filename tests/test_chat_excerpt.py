"""Longer chat comments reach the report, and stay out of `detail`, git and the saved report."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from collectors.ai_logs import collect_claude_code
from collectors.chat_excerpt import MAX_EXCERPT, chat_excerpt
from core import bridge_report_cache as cache
from core.truth_payload import _serialize_event
from tests.event_helpers import make_test_event

SAID = "The booking form now checks the postcode before it is sent, and shows the customer which field to correct."


def _row(content):
    return {"type": "assistant", "timestamp": "2026-12-01T09:00:00Z", "message": {"content": content}}


class ChatExcerptTests(unittest.TestCase):
    def test_what_was_said_without_code_and_tool_rows(self):
        content = [{"type": "text", "text": f"**{SAID}**\n```\nrm x\n```"}, {"type": "tool_use", "text": "run it"}]
        self.assertEqual(chat_excerpt(_row(content)), SAID)
        self.assertLessEqual(len(chat_excerpt(_row(SAID * 9))), MAX_EXCERPT)

    def test_rows_written_by_a_program_have_none(self):
        for text in ('<relay from="coordinator">hello', '@"/Users/kettu/a.png" look', "[Request interrupted by user]", ""):
            self.assertEqual(chat_excerpt(_row(text)), "", text)
        self.assertEqual(chat_excerpt({"message": "plain"}), "")
        self.assertEqual(chat_excerpt(None), "")

    def test_keys_and_passwords_are_masked(self):
        key = "abc123" * 6
        for text in (f"Use {key} for the test", f"API_KEY={key}", "password: hunter2 works", "lösenordet är hunter2 nu"):
            said = chat_excerpt(_row(text))
            self.assertIn("…", said)
            self.assertNotIn("abc123", said)
            self.assertNotIn("hunter2", said)
        lead = "The booking form is ready and can be tried on the staging site by anyone who signs in. "
        for secret in (
            '{"password": "hunter2"}', "**password**: hunter2", "**password:** hunter2", "`password` = `hunter2`", "'token': 'hunter2'",
            'DB_PASSWORD="my hunter2 pass"', "password is **hunter2**", "Authorization: Bearer hunter2", "client_secret => hunter2",
        ):
            said = chat_excerpt(_row(lead + secret))
            self.assertTrue(said.startswith(lead.strip()), secret)
            self.assertNotIn("hunter2", said, secret)
            self.assertNotIn("pass\"", said, secret)
        self.assertEqual(chat_excerpt(_row("The token count is lower now")), "The token count is lower now")

    def test_in_the_report_but_not_in_detail_or_on_disk(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / ".claude" / "projects" / "kettu"
            folder.mkdir(parents=True)
            (folder / "s.jsonl").write_text(json.dumps(_row(SAID)) + "\n" + json.dumps(_row("Done")) + "\n", encoding="utf-8")
            seen = []
            events = collect_claude_code(
                [], datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc), home,
                lambda text, _profiles: seen.append(text) or "kettu", make_test_event,
            )
            self.assertEqual([e.get("excerpt") for e in events], [SAID, None])
            self.assertEqual(events[0]["detail"], SAID[:70])
            self.assertNotIn("which field", " ".join(seen))  # it does not decide the project
            row = _serialize_event(events[0])
            self.assertEqual(row["excerpt"], SAID)

            cache._write_disk(home, "report-x", json.dumps({"days": {"d": {"events": [row]}}}))
            _age, saved = cache._read_disk(home, "report-x")
            self.assertNotIn("excerpt", saved)
            self.assertIn(row["detail"], saved)
            self.assertIn("*", (home / "cache" / ".gitignore").read_text(encoding="utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
