"""The person's own clock across a clock change (``core.local_time.LOCAL_TZ``)."""

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core.analytics import get_date_range, group_by_day
from core.domain import compute_sessions
from core.evidence_store import capture_events, replay_into_events
from core.local_time import LOCAL_TZ

SUMMER, WINTER = timedelta(hours=3), timedelta(hours=2)


@unittest.skipUnless(hasattr(time, "tzset"), "the zone cannot be set on this system")
class LocalZoneTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"TZ": "EET-2EEST,M3.5.0/3,M10.5.0/4"})
        env.start()
        self.addCleanup(time.tzset)
        self.addCleanup(env.stop)
        time.tzset()

    def test_each_date_has_the_offset_it_had(self):
        for month, offset, name in ((1, WINTER, "EET"), (7, SUMMER, "EEST")):
            there = datetime(2026, month, 5, 9, 0, tzinfo=timezone.utc).astimezone(LOCAL_TZ)
            self.assertEqual((there.utcoffset(), there.tzname(), there.hour), (offset, name, 9 + offset.seconds // 3600))

    def test_its_name_is_the_same_in_every_run(self):
        self.assertEqual(str(LOCAL_TZ), "SystemTimezone(EET/EEST)")

    def test_every_moment_around_the_changes_comes_back_the_same(self):
        for change in (datetime(2026, 3, 29, 1, tzinfo=timezone.utc), datetime(2026, 10, 25, 1, tzinfo=timezone.utc)):
            for quarter in range(-16, 16):
                moment = change + timedelta(minutes=15 * quarter)
                self.assertEqual(moment.astimezone(LOCAL_TZ).astimezone(timezone.utc), moment)

    def test_work_after_midnight_in_summer_is_on_its_own_day_all_year(self):
        event = {"timestamp": datetime(2026, 7, 5, 21, 30, tzinfo=timezone.utc)}
        ((day, [found]),) = group_by_day([event], LOCAL_TZ).items()
        self.assertEqual((day, found["local_ts"].isoformat()), ("2026-07-06", "2026-07-06T00:30:00+03:00"))
        start, end = get_date_range("2026-07-06", "2026-07-06", LOCAL_TZ)
        self.assertTrue(start <= event["timestamp"] <= end)
        self.assertEqual(start.astimezone(timezone.utc).hour, 21)

    def test_a_session_over_the_change_is_as_long_as_it_was(self):
        for first in (datetime(2026, 3, 29, 0, 55, tzinfo=timezone.utc), datetime(2026, 10, 25, 0, 55, tzinfo=timezone.utc)):
            events = [{"timestamp": first + timedelta(minutes=m), "source": "x", "detail": ""} for m in (0, 10)]
            (entries,) = group_by_day(events, LOCAL_TZ).values()
            ((start, end, _events),) = compute_sessions(entries, gap_minutes=15)
            self.assertEqual(end - start, timedelta(minutes=10))

    def test_a_line_an_older_version_saved_an_hour_late_is_not_counted_again(self):
        def line(hour, text="offer page"):
            at = datetime(2026, 7, 6, hour, 0, tzinfo=timezone.utc)
            return {"source": "TIMELOG.md", "timestamp": at, "detail": text, "project": "Alpha"}

        def hours(live):
            window = datetime(2026, 7, 6, tzinfo=timezone.utc), datetime(2026, 7, 7, tzinfo=timezone.utc)
            events, _restored = replay_into_events(live, *window, base_dir=base)
            return sorted((e["timestamp"].hour, e["detail"]) for e in events)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "evidence"
            saved = [line(8), line(9), line(12, "gone from its source")]
            capture_events(saved, base_dir=base, captured_at="2026-12-20T10:00:00+00:00")
            # Really at 7 and 8. The last one is all there is, so it stays.
            right = [line(7), line(8)]
            self.assertEqual(hours(right), [(7, "offer page"), (8, "offer page"), (12, "gone from its source")])
            capture_events([line(7)], base_dir=base, captured_at="2026-12-27T10:00:00+00:00")
            self.assertIn((7, "offer page"), hours([]))
            self.assertNotIn((8, "offer page"), hours([]))

    def test_two_prompts_an_hour_apart_in_one_chat_are_both_kept(self):
        def prompt(hour):
            at = datetime(2026, 7, 6, hour, tzinfo=timezone.utc)
            return {"source": "Cursor (agent)", "timestamp": at, "detail": "Offer page", "project": "A"}

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "evidence"
            capture_events([prompt(8)], base_dir=base, captured_at="2026-12-20T10:00:00+00:00")
            window = prompt(0)["timestamp"], prompt(23)["timestamp"]
            self.assertEqual(replay_into_events([prompt(7)], *window, base_dir=base)[1], 1)

    def test_a_record_saved_in_the_same_half_of_the_year_is_kept(self):
        def at(hour):
            return {"source": "TIMELOG.md", "timestamp": datetime(2026, 7, 6, hour, tzinfo=timezone.utc), "detail": "x", "project": "A"}

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "evidence"
            capture_events([at(8)], base_dir=base, captured_at="2026-07-07T10:00:00+00:00")
            window = at(0)["timestamp"], at(23)["timestamp"]
            self.assertEqual(replay_into_events([at(7)], *window, base_dir=base)[1], 1)


if __name__ == "__main__":
    unittest.main()
