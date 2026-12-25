"""GitHub serves only the newest 300 events; a long period must keep those."""

import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from collectors import github as gh
from core.events import make_event

NEWEST = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


class GithubEventLimitTests(unittest.TestCase):
    def collect(self, days, *, total=1000, served_pages=3, error=422):
        """An account with ``total`` events, one per hour, behind GitHub's page limit."""
        self.pages: list[int] = []
        self.notes: list[str] = []

        def web(req, timeout=0):
            page = int(parse_qs(urlsplit(req.full_url).query)["page"][0])
            self.pages.append(page)
            if page > served_pages:
                raise HTTPError(req.full_url, error, "refused", {}, None)
            rows = [
                {
                    "id": str(n),
                    "type": "WatchEvent",
                    "created_at": (NEWEST - timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "repo": {"name": "o/r"},
                    "payload": {},
                }
                for n in range((page - 1) * 100, min(page * 100, total))
            ]
            return io.BytesIO(json.dumps(rows).encode())

        with patch("collectors.github.urlopen", web):
            return gh.collect_public_events(
                [], NEWEST - timedelta(days=days), NEWEST, username="sara", token="tok", notes=self.notes,
                classify_project=lambda text, profiles: "P",
                make_event=lambda s, t, d, p: make_event(s, t, d, p, "Uncategorized"),
                api_base="https://api.github.com",
            )

    def test_long_period_keeps_the_300_events_and_says_where_they_begin(self):
        self.assertEqual(len(self.collect(days=30)), 300)
        self.assertEqual(self.pages, [1, 2, 3], "page 4 is never served")
        self.assertEqual(len(self.notes), 1)
        self.assertIn("before 2026-12-13", self.notes[0])

    def test_a_server_with_a_lower_limit_keeps_what_was_read(self):
        self.assertEqual(len(self.collect(days=30, served_pages=2)), 200)
        self.assertEqual(len(self.notes), 1)

    def test_no_note_when_the_period_is_covered(self):
        self.assertEqual(len(self.collect(days=5)), 121)
        self.assertEqual(self.notes, [])
        self.assertEqual(len(self.collect(days=30, total=250)), 250)
        self.assertEqual(self.notes, [])

    def test_other_errors_are_still_reported(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            self.collect(days=30, served_pages=2, error=500)
        with self.assertRaisesRegex(RuntimeError, "HTTP 422"):
            self.collect(days=30, served_pages=0)


if __name__ == "__main__":
    unittest.main()
