"""Tests for the reported_time record + local store (Phase 1)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.reported_time import (
    ReportedTimeRecord,
    append_record,
    compute_reported_id,
    latest_by_id,
    load_records,
    query,
    reported_hours_by_project_day,
)


class RecordValidationTests(unittest.TestCase):
    def test_manual_requires_note(self):
        with self.assertRaises(ValueError):
            ReportedTimeRecord(date="2026-06-18", project="P", hours=3.0, source="manual", state="confirmed")

    def test_manual_rejects_origin_ref(self):
        with self.assertRaises(ValueError):
            ReportedTimeRecord(date="2026-06-18", project="P", hours=3.0, source="manual", state="confirmed",
                               note="SFTP work", origin_ref=["s1"])

    def test_non_manual_requires_origin_ref(self):
        with self.assertRaises(ValueError):
            ReportedTimeRecord(date="2026-06-18", project="P", hours=1.0, source="session", state="proposed")

    def test_manual_with_note_is_valid_without_origin(self):
        rec = ReportedTimeRecord(
            date="2026-06-18", project="P", hours=3.0, source="manual", state="confirmed",
            note="SFTP + server work",
        )
        self.assertEqual(rec.origin_ref, [])
        self.assertTrue(rec.id)
        self.assertTrue(rec.confirmed_at)  # set for reported states

    def test_invalid_state_and_source_rejected(self):
        with self.assertRaises(ValueError):
            ReportedTimeRecord(date="d", project="p", hours=1, source="session", state="bogus", origin_ref=["x"])
        with self.assertRaises(ValueError):
            ReportedTimeRecord(date="d", project="p", hours=1, source="bogus", state="proposed", origin_ref=["x"])

    def test_id_is_deterministic(self):
        a = compute_reported_id("2026-06-18", "P", "session", ["s2", "s1"], "")
        b = compute_reported_id("2026-06-18", "P", "session", ["s1", "s2"], "")
        self.assertEqual(a, b)  # origin order does not matter


class StoreRoundTripTests(unittest.TestCase):
    def test_append_and_query_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            rec = ReportedTimeRecord(
                date="2026-06-18", project="timelog-extract", hours=2.5, source="session",
                state="confirmed", origin_ref=["2026-06-18-1"],
            )
            append_record(rec, home=home)
            found = query(home, project="timelog-extract", date="2026-06-18", states={"confirmed"})
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].hours, 2.5)
            self.assertEqual(found[0].origin_ref, ["2026-06-18-1"])

    def test_latest_write_wins_per_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            base = dict(date="2026-06-18", project="P", source="session", origin_ref=["s1"])
            append_record(ReportedTimeRecord(hours=2.0, state="proposed", **base), home=home)
            append_record(ReportedTimeRecord(hours=1.5, state="edited", edited_from_hours=2.0, **base), home=home)
            current = latest_by_id(load_records(home))
            self.assertEqual(len(current), 1)  # same id collapsed
            rec = next(iter(current.values()))
            self.assertEqual(rec.state, "edited")
            self.assertEqual(rec.hours, 1.5)
            self.assertEqual(rec.edited_from_hours, 2.0)

    def test_garbled_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            rec = ReportedTimeRecord(date="2026-06-18", project="P", hours=1.0, source="manual",
                                     state="confirmed", note="x")
            path = append_record(rec, home=home)
            with path.open("a", encoding="utf-8") as fh:
                fh.write("{not json\n\n")
            self.assertEqual(len(load_records(home)), 1)


class RenamedProjectTests(unittest.TestCase):
    """Hours approved under a project's earlier name still belong to it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.projects([{"name": "alpha-web", "aliases": ["alpha", "alpha-web"]}, {"name": "beta"}])

    def projects(self, projects):
        (self.data / "timelog_projects.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def save(self, project, hours, *, state="confirmed", ref="s1", **more):
        rec = ReportedTimeRecord("2026-11-20", project, hours, more.pop("source", "session"), state, [ref] if ref else [], **more)
        append_record(rec, data_dir=self.data)
        return rec

    def totals(self):
        return reported_hours_by_project_day(data_dir=self.data)

    def test_hours_follow_the_project_to_its_new_name(self):
        old = self.save("alpha", 2.0)
        self.save("alpha", 1.0, source="manual", ref=None, note="call")
        self.assertEqual(self.totals(), {("alpha-web", "2026-11-20"): 3.0})
        self.assertIn(old.id, latest_by_id(load_records(data_dir=self.data)))

    def test_a_day_answered_again_after_the_rename_counts_once(self):
        self.save("alpha", 2.0)
        self.save("alpha-web", 2.5, ref="s2")
        self.assertEqual(self.totals(), {("alpha-web", "2026-11-20"): 2.5})
        self.save("alpha-web", 2.5, ref="s2", state="dismissed")
        self.assertEqual(self.totals(), {})

    def test_a_replaced_answer_stays_replaced_after_another_rename(self):
        self.save("alpha", 2.0)
        self.save("alpha-web", 2.5, ref="s2")
        self.projects([{"name": "gamma", "aliases": ["alpha", "alpha-web"]}])
        self.assertEqual(self.totals(), {("gamma", "2026-11-20"): 2.5})

    def test_another_issue_on_the_same_day_does_not_replace_the_first(self):
        self.save("alpha", 1.0, issue_key="KAN-1")
        self.save("alpha-web", 2.0, issue_key="KAN-2")
        self.assertEqual(self.totals(), {("alpha-web", "2026-11-20"): 3.0})
        self.save("alpha-web", 1.5, issue_key="KAN-1")
        self.assertEqual(self.totals(), {("alpha-web", "2026-11-20"): 3.5})
        self.save("alpha-web", 4.0, ref="s3")  # the whole day, without an issue
        self.assertNotIn(1.0, [r.hours for r in load_records(data_dir=self.data)])

    def test_a_name_in_use_or_claimed_twice_is_left_alone(self):
        self.save("alpha", 2.0)
        self.projects([{"name": "alpha"}, {"name": "alpha-web", "aliases": ["alpha"]}])
        self.assertEqual(self.totals(), {("alpha", "2026-11-20"): 2.0})
        self.projects([{"name": "beta", "aliases": ["alpha"]}, {"name": "alpha-web", "aliases": ["alpha"]}])
        self.assertEqual(self.totals(), {("alpha", "2026-11-20"): 2.0})

    def test_an_unreadable_config_changes_nothing(self):
        self.save("alpha", 2.0)
        for text in ("{", "[1]", '{"projects": 3}'):
            (self.data / "timelog_projects.json").write_text(text, encoding="utf-8")
            self.assertEqual(self.totals(), {("alpha", "2026-11-20"): 2.0})


class AggregationTests(unittest.TestCase):
    def test_reported_hours_sums_confirmed_and_edited_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            append_record(ReportedTimeRecord(date="2026-06-18", project="P", hours=2.0, source="session",
                                             state="confirmed", origin_ref=["a"]), home=home)
            append_record(ReportedTimeRecord(date="2026-06-18", project="P", hours=3.0, source="manual",
                                             state="confirmed", note="SFTP"), home=home)
            append_record(ReportedTimeRecord(date="2026-06-18", project="P", hours=9.0, source="session",
                                             state="proposed", origin_ref=["b"]), home=home)
            append_record(ReportedTimeRecord(date="2026-06-18", project="Q", hours=1.0, source="session",
                                             state="dismissed", origin_ref=["c"]), home=home)
            totals = reported_hours_by_project_day(home)
            # Confirmed session (2.0) + manual (3.0) for P; proposed and dismissed excluded.
            self.assertEqual(totals[("P", "2026-06-18")], 5.0)
            self.assertNotIn(("Q", "2026-06-18"), totals)

    def test_empty_store_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(reported_hours_by_project_day(Path(tmp)), {})
            self.assertEqual(load_records(Path(tmp)), [])


class IssueKeyTests(unittest.TestCase):
    """Phase 3b: optional issue_key, distinctness, and backward-compatible ids."""

    def test_issue_key_survives_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            append_record(
                ReportedTimeRecord(date="2026-04-10", project="P", hours=2.0, source="session",
                                   state="confirmed", origin_ref=["a"], issue_key="KAN-2"),
                home=home,
            )
            (rec,) = load_records(home)
            self.assertEqual(rec.issue_key, "KAN-2")

    def test_two_issues_same_project_day_are_distinct(self):
        a = ReportedTimeRecord(date="2026-04-10", project="P", hours=1.0, source="session",
                               state="confirmed", origin_ref=["x"], issue_key="KAN-2")
        b = ReportedTimeRecord(date="2026-04-10", project="P", hours=1.0, source="session",
                               state="confirmed", origin_ref=["x"], issue_key="KAN-3")
        self.assertNotEqual(a.id, b.id)

    def test_no_issue_key_keeps_pre_3b_id(self):
        # A record without issue_key must keep the Phase 3 id so existing stored
        # ids are unchanged. Assert the literal pre-3b hash (basis
        # "2026-04-10|P|session|x") rather than re-calling compute_reported_id, so
        # a regression inside the helper can't update both sides and still pass.
        rec = ReportedTimeRecord(date="2026-04-10", project="P", hours=1.0, source="session",
                                 state="confirmed", origin_ref=["x"])
        self.assertEqual(rec.id, "8cddba63b532527a")

    def test_blank_issue_key_normalizes_to_none(self):
        rec = ReportedTimeRecord(date="2026-04-10", project="P", hours=1.0, source="session",
                                 state="confirmed", origin_ref=["x"], issue_key="  ")
        self.assertIsNone(rec.issue_key)


if __name__ == "__main__":
    unittest.main()
