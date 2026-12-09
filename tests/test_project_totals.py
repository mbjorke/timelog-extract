"""Tests for per-project totals (confirmed vs detected max) and its serve route."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.local_bridge import BridgeConfig, handle
from core.project_totals import project_totals
from core.reported_time import ReportedTimeRecord, append_records


def _observed(data_dir: Path, month: str, rows: list[dict]) -> None:
    base = data_dir / "observed"
    base.mkdir(parents=True, exist_ok=True)
    with (base / f"{month}.jsonl").open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def _confirmed(day: str, project: str, hours: float, state: str = "confirmed") -> ReportedTimeRecord:
    return ReportedTimeRecord(date=day, project=project, hours=hours, source="session", state=state, origin_ref=[f"{project}-{day}"])


class ProjectTotalsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_data_dir(self):
        self.assertEqual(
            project_totals(data_dir=self.data_dir),
            {"projects": [], "confirmedWindow": None, "detectedWindow": None},
        )

    def test_confirmed_and_detected_stay_apart(self):
        _observed(self.data_dir, "2026-11", [
            {"project": "alpha", "date": "2026-11-03", "hours": 4.0},
            {"project": "alpha", "date": "2026-11-04", "hours": 2.5},
            {"project": "beta", "date": "2026-11-05", "hours": 1.0},
        ])
        append_records([
            _confirmed("2026-11-03", "alpha", 3.0),
            _confirmed("2026-11-10", "alpha", 2.0),
            _confirmed("2026-11-05", "beta", 1.0, state="dismissed"),
        ], data_dir=self.data_dir)

        out = project_totals(data_dir=self.data_dir)
        by = {r["project"]: r for r in out["projects"]}
        self.assertEqual(by["alpha"]["confirmedHours"], 5.0)
        self.assertEqual(by["alpha"]["confirmedDays"], 2)
        self.assertEqual((by["alpha"]["confirmedFrom"], by["alpha"]["confirmedTo"]), ("2026-11-03", "2026-11-10"))
        self.assertEqual(by["alpha"]["detectedMaxHours"], 6.5)
        # Dismissed hours never count as confirmed.
        self.assertEqual(by["beta"]["confirmedHours"], 0.0)
        self.assertIsNone(by["beta"]["confirmedFrom"])
        self.assertEqual(by["beta"]["detectedMaxHours"], 1.0)
        self.assertEqual([r["project"] for r in out["projects"]], ["alpha", "beta"])
        self.assertEqual(out["detectedWindow"], {"from": "2026-11-03", "to": "2026-11-05"})
        self.assertEqual(out["confirmedWindow"], {"from": "2026-11-03", "to": "2026-11-10"})

    def test_serve_route(self):
        _observed(self.data_dir, "2026-12", [{"project": "alpha", "date": "2026-12-01", "hours": 1.25}])
        config = BridgeConfig(port=0, projects_config=self.data_dir / "timelog_projects.json", data_dir=self.data_dir)
        status, payload = handle("project-totals", {}, config)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["projects"][0]["detectedMaxHours"], 1.25)


if __name__ == "__main__":
    unittest.main()
