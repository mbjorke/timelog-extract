"""Review offers websites even without Screen Time (onboarding UX walk: Johan's wp-admin)."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from core.browser_days import _days, cluster_hours, observed_browser_hours_by_day
from core.chrome_epoch import CHROME_EPOCH_DELTA_US


def _cu(ts: datetime) -> int:
    return int(ts.timestamp() * 1_000_000) + CHROME_EPOCH_DELTA_US


class BrowserDaysTests(unittest.TestCase):
    def test_clusters_split_on_a_15_minute_gap(self):
        t0 = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
        stamps = [t0 + timedelta(minutes=m) for m in (0, 10, 20, 60, 66)]
        # 09:00-09:20 (+5) and 10:00-10:06 (+5) = 25 + 11 minutes
        self.assertAlmostEqual(cluster_hours(stamps), round(36 / 60, 2))
        self.assertEqual(cluster_hours([]), 0.0)

    def test_days_window_is_capped(self):
        self.assertEqual(_days("2026-12-14", "2026-12-20", 3), ["2026-12-18", "2026-12-19", "2026-12-20"])

    def test_hours_per_day_skip_noise_and_empty_days(self):
        t0 = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)
        rows = {
            "2026-12-15": [(_cu(t0 + timedelta(minutes=m)), "https://client.example/wp-admin/x", "Edit") for m in range(0, 60, 6)],
            "2026-12-16": [],
        }
        with mock.patch(
            "scripts.calibration.gap_day_triage.fetch_chrome_rows_for_day",
            side_effect=lambda day, home: rows.get(day, []),
        ):
            out = observed_browser_hours_by_day("2026-12-15", "2026-12-16")
        self.assertEqual(list(out), ["2026-12-15"])
        self.assertAlmostEqual(out["2026-12-15"], round((54 + 5) / 60, 2))

    def test_review_falls_back_to_browser_days_without_screen_time(self):
        from core import cli_triage_map_context as ctx

        captured = {}

        def gap_rows(**kwargs):
            captured.update(kwargs)
            return []

        report = mock.Mock(included_events=[])
        with mock.patch.object(ctx, "build_triage_plan_dict", return_value={"days": []}), \
            mock.patch.object(ctx, "load_triage_profiles", return_value=[]), \
            mock.patch.object(ctx, "build_url_candidates_from_gap_days", side_effect=gap_rows), \
            mock.patch("core.report_service.run_timelog_report", return_value=report), \
            mock.patch("core.browser_days.observed_browser_hours_by_day", return_value={"2026-12-15": 2.0}):
            ctx.load_triage_map_session(
                date_from="2026-12-14", date_to="2026-12-20", projects_config="/nope.json",
                max_rows=10, min_events=2, include_low_signal=False, max_days=7,
            )
        self.assertEqual(captured["day_unexplained_hours"], {"2026-12-15": 2.0})


if __name__ == "__main__":
    unittest.main()
