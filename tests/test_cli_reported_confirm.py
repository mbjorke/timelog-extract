"""Tests for `gittan reported confirm` — prompt-free confirm for apps (web Tid view)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import typer
from typer.testing import CliRunner

from core import reported_time as rt
from core.cli import app
from core.cli_reported import parse_confirm_item
from tests.test_cli_reported import _temp_store


def _proposal(project="Alpha", day="2026-06-18", hours=2.5, issue_key=None):
    return rt.ReportedTimeRecord(
        date=day, project=project, hours=hours, source="session",
        state="proposed", origin_ref=[f"{day}T1000"], issue_key=issue_key,
    )


def _invoke(args, proposals):
    with patch("core.report_service.run_timelog_report", return_value=SimpleNamespace()) as run, patch(
        "core.cli_reported.build_reported_proposals", return_value=proposals
    ):
        result = CliRunner().invoke(app, ["reported", "confirm", *args])
    return result, run


class ParseItemTests(unittest.TestCase):
    def test_project_and_day(self):
        self.assertEqual(parse_confirm_item("kettu-portal@2026-11-23"), ("kettu-portal", "2026-11-23", None))

    def test_with_hours(self):
        self.assertEqual(parse_confirm_item("kettu-portal@2026-11-23=2.5"), ("kettu-portal", "2026-11-23", 2.5))

    def test_project_name_may_contain_at_and_equals(self):
        self.assertEqual(parse_confirm_item("a=b@c@2026-11-23=1"), ("a=b@c", "2026-11-23", 1.0))

    def test_rejects_bad_items(self):
        for raw in ("kettu-portal", "@2026-11-23", "p@23.11.2026", "p@2026-11-23=0", "p@2026-11-23=x",
                    "p@2026-11-23=", "p@2026-11-23=inf", "p@2026-11-23=1e309", "p@2026-11-23=nan",
                    "p@2026-02-30", "p@2026-13-01=1"):
            with self.assertRaises(typer.BadParameter, msg=raw):
                parse_confirm_item(raw)


class ConfirmCommandTests(unittest.TestCase):
    def test_confirms_observed_project_day_without_prompting(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, run = _invoke(["--item", "Alpha@2026-06-18"], [_proposal()])
            self.assertEqual(result.exit_code, 0, msg=result.output)
            recs = rt.query(states={"confirmed"})
            self.assertEqual([(r.project, r.date, r.hours) for r in recs], [("Alpha", "2026-06-18", 2.5)])
            self.assertIn("confirmed=1", result.output)

    def test_report_covers_exactly_the_items_days(self):
        tmp, store = _temp_store()
        with tmp, store:
            _, run = _invoke(
                ["--item", "Alpha@2026-06-20", "--item", "Alpha@2026-06-18"],
                [_proposal(day="2026-06-18"), _proposal(day="2026-06-20")],
            )
            args = run.call_args[0]
            self.assertEqual((args[1], args[2]), ("2026-06-18", "2026-06-20"))

    def test_different_hours_are_stored_as_edited(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, _ = _invoke(["--item", "Alpha@2026-06-18=2"], [_proposal(hours=2.5)])
            self.assertEqual(result.exit_code, 0, msg=result.output)
            (rec,) = rt.query(states={"edited"})
            self.assertEqual((rec.hours, rec.edited_from_hours), (2.0, 2.5))

    def test_same_hours_stay_confirmed(self):
        tmp, store = _temp_store()
        with tmp, store:
            _invoke(["--item", "Alpha@2026-06-18=2.5"], [_proposal(hours=2.5)])
            self.assertEqual(len(rt.query(states={"confirmed"})), 1)
            self.assertEqual(rt.query(states={"edited"}), [])

    def test_unobserved_time_is_refused_not_invented(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, _ = _invoke(["--item", "Beta@2026-06-18=3"], [_proposal()])
            self.assertEqual(result.exit_code, 2)
            self.assertIn("missing=1", result.output)
            self.assertEqual(rt.query(), [])

    def test_already_reported_is_not_written_twice(self):
        tmp, store = _temp_store()
        with tmp, store:
            _invoke(["--item", "Alpha@2026-06-18"], [_proposal()])
            result, _ = _invoke(["--item", "Alpha@2026-06-18"], [_proposal()])
            self.assertIn("already=1", result.output)
            self.assertEqual(len(rt.query(states={"confirmed"})), 1)

    def test_day_reviewed_per_issue_is_not_confirmed_again(self):
        # `reported review --git-repo` stores per-issue records; a whole-day confirm
        # must not add the day again (NoCFO would invoice it twice).
        tmp, store = _temp_store()
        with tmp, store:
            rt.append_record(rt.ReportedTimeRecord(
                date="2026-06-18", project="Alpha", hours=2.5, source="session",
                state="confirmed", origin_ref=["2026-06-18T1000"], issue_key="KAN-2",
            ))
            result, _ = _invoke(["--item", "Alpha@2026-06-18"], [_proposal()])
            self.assertEqual(result.exit_code, 0, msg=result.output)
            self.assertIn("already=1", result.output)
            self.assertEqual(len(rt.query(states={"confirmed", "edited"})), 1)

    def test_one_cent_less_is_an_edit(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, _ = _invoke(["--item", "Alpha@2026-06-18=2.49"], [_proposal(hours=2.5)])
            self.assertEqual(result.exit_code, 0, msg=result.output)
            recs = rt.query(states={"edited"})
            self.assertEqual([(r.hours, r.edited_from_hours) for r in recs], [(2.49, 2.5)])

    def test_equal_hours_stay_confirmed(self):
        tmp, store = _temp_store()
        with tmp, store:
            _invoke(["--item", "Alpha@2026-06-18=2.50"], [_proposal(hours=2.5)])
            self.assertEqual(len(rt.query(states={"confirmed"})), 1)
            self.assertEqual(rt.query(states={"edited"}), [])

    def test_duplicate_item_counts_once_in_dry_run(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, _ = _invoke(["--dry-run", "--item", "Alpha@2026-06-18", "--item", "Alpha@2026-06-18"], [_proposal()])
            self.assertIn("confirmed=1", result.output)
            self.assertIn("already=1", result.output)
            self.assertEqual(rt.query(), [])

    def test_dry_run_writes_nothing(self):
        tmp, store = _temp_store()
        with tmp, store:
            result, _ = _invoke(["--item", "Alpha@2026-06-18", "--dry-run"], [_proposal()])
            self.assertEqual(result.exit_code, 0, msg=result.output)
            self.assertIn("Would confirm", result.output)
            self.assertEqual(rt.query(), [])

    def test_confirmed_hours_reach_the_invoice_read_layer(self):
        tmp, store = _temp_store()
        with tmp, store:
            _invoke(["--item", "Alpha@2026-06-18=2"], [_proposal(hours=2.5)])
            self.assertEqual(rt.reported_hours_by_project_day(), {("Alpha", "2026-06-18"): 2.0})


if __name__ == "__main__":
    unittest.main()
