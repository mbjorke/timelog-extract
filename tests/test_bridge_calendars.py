"""Pick calendars from hive (onboarding UX walk: Elin's time lives in a "Tid" calendar)."""

import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from core.bridge_calendars import handle_calendars
from core.bridge_sync import resolve_calendar_names

COCOA = datetime(2001, 1, 1, tzinfo=timezone.utc).timestamp()


def make_calendar_db(home: Path, calendars: dict[str, int]) -> None:
    folder = home / "Library" / "Group Containers" / "group.com.apple.calendar"
    folder.mkdir(parents=True)
    conn = sqlite3.connect(folder / "Calendar.sqlitedb")
    conn.executescript(
        "CREATE TABLE Calendar(ROWID INTEGER PRIMARY KEY, title TEXT);"
        "CREATE TABLE CalendarItem(ROWID INTEGER PRIMARY KEY, calendar_id INTEGER, summary TEXT,"
        " start_date REAL, end_date REAL, all_day INTEGER DEFAULT 0);"
    )
    start = datetime.now(timezone.utc) - timedelta(days=2)
    for title, n in calendars.items():
        cid = conn.execute("INSERT INTO Calendar(title) VALUES(?)", (title,)).lastrowid
        for i in range(n):
            s = start + timedelta(hours=i)
            conn.execute(
                "INSERT INTO CalendarItem(calendar_id, summary, start_date, end_date) VALUES(?,?,?,?)",
                (cid, f"block {i}", s.timestamp() - COCOA, (s + timedelta(hours=1)).timestamp() - COCOA),
            )
    conn.commit()
    conn.close()


class CalendarRouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.home = root / "home"
        self.data_dir = self.home / ".gittan"
        self.data_dir.mkdir(parents=True)
        self.config = self.data_dir / "timelog_projects.json"
        self.lock = threading.Lock()
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITTAN_CALENDAR_NAMES", None)
        make_calendar_db(self.home, {"Tid": 5, "Möten": 2, "Familj": 0})
        self.saved = 0

    def call(self, body):
        def on_saved():
            self.saved += 1

        return handle_calendars(
            body, projects_config=self.config, data_dir=self.data_dir, lock=self.lock, on_saved=on_saved, home=self.home
        )

    def test_lists_calendars_busiest_first(self):
        status, body = self.call({"action": "show"})
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual([c["title"] for c in data["available"]], ["Tid", "Möten", "Familj"])
        self.assertEqual(data["available"][0]["recentEvents"], 5)
        self.assertEqual(data["selected"], [])
        self.assertEqual(data["source"], "none")

    def test_set_writes_the_file_reports_read(self):
        status, body = self.call(
            {"action": "set", "calendars": [{"title": "tid", "role": "primary_claim"}, {"title": "Möten", "role": "scheduled_context"}]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.saved, 1)
        self.assertEqual(resolve_calendar_names(self.config, self.data_dir), "Tid:primary_claim,Möten:scheduled_context")
        self.assertEqual(body["data"]["source"], "file")
        self.assertEqual(
            body["data"]["selected"],
            [{"title": "Tid", "role": "primary_claim"}, {"title": "Möten", "role": "scheduled_context"}],
        )
        self.call({"action": "set", "calendars": []})
        self.assertFalse((self.data_dir / "calendar-names").exists())

    def test_refuses_unknown_calendars_and_roles(self):
        self.assertEqual(self.call({"action": "set", "calendars": [{"title": "Nope", "role": "primary_claim"}]})[0], 400)
        self.assertEqual(self.call({"action": "set", "calendars": [{"title": "Tid", "role": "billable"}]})[0], 400)
        self.assertEqual(self.call({"action": "set", "calendars": "Tid"})[0], 400)
        self.assertEqual(self.call({"action": "nope"})[0], 400)
        self.assertEqual(self.saved, 0)

    def test_no_calendar_store_says_why(self):
        with tempfile.TemporaryDirectory() as empty:
            status, body = handle_calendars(
                {"action": "show"}, projects_config=self.config, data_dir=self.data_dir, lock=self.lock, home=Path(empty)
            )
        self.assertEqual(body["data"]["available"], [])
        self.assertIn("not found", body["data"]["status"])


if __name__ == "__main__":
    unittest.main()
