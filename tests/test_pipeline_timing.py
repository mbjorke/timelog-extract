"""Each source's status says how long it took to read."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from core.pipeline import _run_collector

DAY = datetime(2026, 11, 24, tzinfo=timezone.utc)


def _spec(collector):
    return SimpleNamespace(name="Example", collector=collector, enabled=True, reason=None)


class CollectorTimingTests(unittest.TestCase):
    def test_a_source_that_answers_has_events_and_seconds(self):
        events, status = _run_collector(_spec(lambda *_: [{"detail": "a"}]), [], DAY, DAY)
        self.assertEqual(events, [{"detail": "a"}])
        self.assertEqual((status["enabled"], status["reason"], status["events"]), (True, "", 1))
        self.assertGreaterEqual(status["seconds"], 0)

    def test_a_source_that_fails_is_off_but_still_timed(self):
        def broken(*_):
            raise OSError("no access")

        events, status = _run_collector(_spec(broken), [], DAY, DAY)
        self.assertEqual(events, [])
        self.assertEqual((status["enabled"], status["reason"], status["events"]), (False, "collector error: no access", 0))
        self.assertGreaterEqual(status["seconds"], 0)


if __name__ == "__main__":
    unittest.main()
