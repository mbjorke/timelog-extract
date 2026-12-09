"""A block in a time-report calendar counts its duration as hours (spec step 5).

See docs/specs/scheduled-reported-time-bridge.md: a ``primary_claim`` calendar
event is a user-authored time entry, so a 09:00-11:00 block is two hours. A
``scheduled_context`` (meetings) event stays a point in time.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectors.calendar import ROLE_PRIMARY_CLAIM, ROLE_SCHEDULED_CONTEXT, collect_calendar
from core.analytics import estimate_hours_by_day, group_by_day
from core.domain import compute_sessions, event_end_ts, session_duration_hours
from core.project_hours import build_project_reports_from_sessions
from core.sources import AI_SOURCES
from tests.test_collectors_calendar import _make_event, _write_calendar_db

UTC = timezone.utc
DAY = datetime(2026, 4, 1, tzinfo=UTC)


def _at(h, m=0):
    return DAY + timedelta(hours=h, minutes=m)


def _ev(source, ts, project="Acme", span_end=None, label=None):
    event = {"source": source, "timestamp": ts, "detail": source, "project": project}
    if span_end is not None:
        event["span_end"] = span_end
    if label:
        event["anchors"] = {"label": label}
    return event


def _project_hours(events):
    days = group_by_day(events, UTC)

    def _dur(evts, start, end, min_s, min_p):
        return session_duration_hours(evts, start, end, min_s, min_p, AI_SOURCES)

    overall = estimate_hours_by_day(days, 15, 15, 5, compute_sessions, _dur)
    reports = build_project_reports_from_sessions(
        overall,
        session_duration_hours_fn=session_duration_hours,
        min_session_minutes=15,
        min_session_passive_minutes=5,
        gap_minutes=15,
    )
    totals = {p: sum(d["hours"] for d in days_.values()) for p, days_ in reports.items()}
    return overall, totals


class EventEndTests(unittest.TestCase):
    def test_point_event_ends_at_its_timestamp(self):
        ev = _ev("Cursor", _at(9))
        ev["local_ts"] = ev["timestamp"]
        self.assertEqual(event_end_ts(ev), _at(9))

    def test_span_event_ends_at_span_end(self):
        ev = _ev("Calendar", _at(9), span_end=_at(11))
        ev["local_ts"] = ev["timestamp"]
        self.assertEqual(event_end_ts(ev), _at(11))

    def test_span_end_before_start_is_ignored(self):
        ev = _ev("Calendar", _at(9), span_end=_at(8))
        ev["local_ts"] = ev["timestamp"]
        self.assertEqual(event_end_ts(ev), _at(9))

    def test_span_end_converted_to_local_zone(self):
        local = timezone(timedelta(hours=2))
        ev = _ev("Calendar", _at(9), span_end=_at(11))
        ev["local_ts"] = ev["timestamp"].astimezone(local)
        self.assertEqual(event_end_ts(ev).utcoffset(), timedelta(hours=2))
        self.assertEqual(event_end_ts(ev), _at(11))


class BlockHoursTests(unittest.TestCase):
    def test_two_hour_block_counts_two_hours(self):
        overall, totals = _project_hours(
            [_ev("Calendar", _at(9), span_end=_at(11), label="Acme")]
        )
        day = overall["2026-04-01"]
        self.assertAlmostEqual(day["hours"], 2.0)
        self.assertAlmostEqual(totals["Acme"], 2.0)

    def test_work_inside_block_is_not_double_counted(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(11), label="Acme"),
            _ev("Cursor", _at(9, 30)),
            _ev("Cursor", _at(10, 0)),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 2.0)
        self.assertEqual(len(overall["2026-04-01"]["sessions"]), 1)
        self.assertAlmostEqual(totals["Acme"], 2.0)

    def test_work_right_after_block_joins_the_session(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(11), label="Acme"),
            _ev("Cursor", _at(11, 10)),
            _ev("Cursor", _at(11, 20)),
            _ev("Cursor", _at(11, 30)),
        ]
        overall, _ = _project_hours(events)
        self.assertEqual(len(overall["2026-04-01"]["sessions"]), 1)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 2.5)

    def test_two_blocks_for_two_projects(self):
        events = [
            _ev("Calendar", _at(8), project="Acme", span_end=_at(10), label="Acme"),
            _ev("Calendar", _at(13), project="Beta", span_end=_at(14, 30), label="Beta"),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 3.5)
        self.assertAlmostEqual(totals["Acme"], 2.0)
        self.assertAlmostEqual(totals["Beta"], 1.5)

    def test_break_between_two_blocks_is_not_counted(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(10), label="Acme"),
            _ev("Calendar", _at(10, 10), span_end=_at(11), label="Acme"),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 1 + 50 / 60)
        self.assertAlmostEqual(totals["Acme"], 1 + 50 / 60)

    def test_work_in_the_break_still_bridges_it(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(10), label="Acme"),
            _ev("Cursor", _at(10, 5)),
            _ev("Calendar", _at(10, 10), span_end=_at(11), label="Acme"),
        ]
        overall, _ = _project_hours(events)
        self.assertEqual(len(overall["2026-04-01"]["sessions"]), 1)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 2.0)

    def test_short_block_keeps_its_entered_length(self):
        overall, totals = _project_hours(
            [_ev("Calendar", _at(9), span_end=_at(9, 2), label="Acme")]
        )
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 2 / 60)
        self.assertAlmostEqual(totals["Acme"], 2 / 60)

    def test_block_keeps_its_hours_against_other_project_events_inside(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(11), label="Acme"),
            _ev("TIMELOG.md", _at(10), project="Beta"),
        ]
        _, totals = _project_hours(events)
        self.assertAlmostEqual(totals["Acme"], 2.0)
        self.assertAlmostEqual(totals.get("Beta", 0.0), 0.0)

    def test_work_after_block_goes_to_its_own_project(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(10), label="Acme"),
            _ev("Cursor", _at(10, 5), project="Beta"),
            _ev("Cursor", _at(10, 18), project="Beta"),
            _ev("Cursor", _at(10, 30), project="Beta"),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 1.5)
        self.assertAlmostEqual(totals["Acme"], 1.0)
        self.assertAlmostEqual(totals["Beta"], 0.5)

    def test_event_inside_block_gets_no_later_hours(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(11), label="Acme"),
            _ev("TIMELOG.md", _at(10), project="Beta"),
            _ev("Cursor", _at(11, 5), project="Gamma"),
            _ev("Cursor", _at(11, 18), project="Gamma"),
            _ev("Cursor", _at(11, 30), project="Gamma"),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 2.5)
        self.assertAlmostEqual(totals["Acme"], 2.0)
        self.assertAlmostEqual(totals.get("Beta", 0.0), 0.0)
        self.assertAlmostEqual(totals["Gamma"], 0.5)

    def test_overlapping_blocks_do_not_swallow_later_work(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(11), label="Acme"),
            _ev("Calendar", _at(10), project="Beta", span_end=_at(12), label="Beta"),
            _ev("TIMELOG.md", _at(12, 5), project="Gamma"),
            _ev("TIMELOG.md", _at(12, 18), project="Gamma"),
            _ev("TIMELOG.md", _at(12, 30), project="Gamma"),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(overall["2026-04-01"]["hours"], 3.5)
        self.assertAlmostEqual(totals["Acme"] + totals["Beta"], 3.0)
        self.assertAlmostEqual(totals["Acme"], 1.5)
        self.assertAlmostEqual(totals["Gamma"], 0.5)

    def test_session_floor_stays_with_the_block_project(self):
        events = [
            _ev("Calendar", _at(9), span_end=_at(9, 2), label="Acme"),
            _ev("TIMELOG.md", _at(9, 1)),
        ]
        overall, totals = _project_hours(events)
        self.assertAlmostEqual(totals["Acme"], overall["2026-04-01"]["hours"])


class CollectorSpanTests(unittest.TestCase):
    def _collect(self, role):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _write_calendar_db(home, [{
                "calendar": "Tid",
                "summary": "Acme",
                "start": _at(9),
                "end": _at(11),
            }])
            return collect_calendar(
                [],
                DAY,
                DAY + timedelta(hours=23, minutes=59),
                home,
                lambda _hay, _profiles: "Acme",
                _make_event,
                calendar_roles={"tid": role},
            )

    def test_time_report_calendar_event_carries_its_end(self):
        out = self._collect(ROLE_PRIMARY_CLAIM)
        self.assertEqual(out[0]["span_end"], _at(11))
        _, totals = _project_hours(out)
        self.assertAlmostEqual(totals["Acme"], 2.0)

    def test_meetings_calendar_event_stays_a_point(self):
        out = self._collect(ROLE_SCHEDULED_CONTEXT)
        self.assertNotIn("span_end", out[0])
        overall, _ = _project_hours(out)
        self.assertLess(overall["2026-04-01"]["hours"], 0.5)


if __name__ == "__main__":
    unittest.main()
