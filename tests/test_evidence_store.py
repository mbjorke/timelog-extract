"""Tests for the durable JSONL evidence store (GH-151, slice 2 / item 3)."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from core.evidence_store import (
    capture_events,
    erase_store,
    events_dir,
    evidence_base_dir,
    export_store,
    load_store_state,
    maybe_replay,
    prune_older_than,
    replay_into_events,
    store_health,
)


def _ev(source, ts, detail, project="Alpha"):
    return {"source": source, "timestamp": ts, "detail": detail, "project": project}


class TestEvidenceStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "evidence"

    def tearDown(self):
        self._tmp.cleanup()

    def _lines(self, month):
        path = events_dir(self.base) / f"{month}.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_appends_and_is_idempotent(self):
        events = [
            _ev("Cursor", "2026-06-18T09:00:00+00:00", "a"),
            _ev("Cursor", "2026-06-18T09:05:00+00:00", "b"),
        ]
        first = capture_events(events, base_dir=self.base, captured_at="2026-06-18T10:00:00+00:00")
        self.assertEqual(first["appended"], 2)
        self.assertEqual(len(self._lines("2026-06")), 2)

        # Re-capturing the same events writes nothing new (dedup on fingerprint).
        second = capture_events(events, base_dir=self.base, captured_at="2026-06-19T10:00:00+00:00")
        self.assertEqual(second["appended"], 0)
        self.assertEqual(second["skipped"], 2)
        self.assertEqual(len(self._lines("2026-06")), 2)

    def test_alias_source_capture_is_idempotent(self):
        # Legacy Windsurf already in the store; Devin Desktop must not append again.
        first = capture_events(
            [_ev("Windsurf", "2026-06-18T09:00:00+00:00", "same-obs")],
            base_dir=self.base,
            captured_at="2026-06-18T10:00:00+00:00",
        )
        self.assertEqual(first["appended"], 1)
        second = capture_events(
            [_ev("Devin Desktop", "2026-06-18T09:00:00+00:00", "same-obs")],
            base_dir=self.base,
            captured_at="2026-06-19T10:00:00+00:00",
        )
        self.assertEqual(second["appended"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(self._lines("2026-06")), 1)

    def test_alias_sources_dedupe_within_same_capture(self):
        result = capture_events(
            [
                _ev("Windsurf", "2026-06-18T09:00:00+00:00", "same-obs"),
                _ev("Devin Desktop", "2026-06-18T09:00:00+00:00", "same-obs"),
            ],
            base_dir=self.base,
            captured_at="2026-06-18T10:00:00+00:00",
        )
        self.assertEqual(result["appended"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(len(self._lines("2026-06")), 1)

    def test_no_store_created_for_empty_events(self):
        result = capture_events([], base_dir=self.base)
        self.assertEqual(result["appended"], 0)
        self.assertFalse(events_dir(self.base).exists())

    def test_hash_chain_links_records(self):
        events = [
            _ev("Cursor", "2026-06-18T09:00:00+00:00", "a"),
            _ev("Cursor", "2026-06-18T09:05:00+00:00", "b"),
        ]
        capture_events(events, base_dir=self.base, captured_at="2026-06-18T10:00:00+00:00")
        recs = self._lines("2026-06")
        self.assertIsNone(recs[0]["prev_hash"])
        self.assertEqual(recs[1]["prev_hash"], recs[0]["content_hash"])

    def test_chain_continues_across_captures(self):
        capture_events([_ev("Cursor", "2026-06-18T09:00:00+00:00", "a")], base_dir=self.base, captured_at="2026-06-18T10:00:00+00:00")
        capture_events([_ev("Cursor", "2026-06-18T11:00:00+00:00", "c")], base_dir=self.base, captured_at="2026-06-18T12:00:00+00:00")
        recs = self._lines("2026-06")
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[1]["prev_hash"], recs[0]["content_hash"])

    def test_month_bucketing(self):
        events = [
            _ev("Cursor", "2026-05-30T09:00:00+00:00", "may"),
            _ev("Cursor", "2026-06-01T09:00:00+00:00", "jun"),
        ]
        result = capture_events(events, base_dir=self.base, captured_at="2026-06-02T10:00:00+00:00")
        self.assertEqual(result["months"], ["2026-05", "2026-06"])
        self.assertEqual(len(self._lines("2026-05")), 1)
        self.assertEqual(len(self._lines("2026-06")), 1)

    def test_load_store_state_roundtrip(self):
        capture_events([_ev("Cursor", "2026-06-18T09:00:00+00:00", "a")], base_dir=self.base, captured_at="2026-06-18T10:00:00+00:00")
        fingerprints, last_hash = load_store_state(events_dir(self.base))
        self.assertEqual(len(fingerprints), 1)
        self.assertIn("2026-06", last_hash)

    def test_default_base_dir_is_gittan_home(self):
        self.assertEqual(evidence_base_dir(Path("/home/x")), Path("/home/x/.gittan/evidence"))

    def test_default_base_dir_honours_gittan_home_env(self):
        import os
        from unittest.mock import patch

        with patch.dict(os.environ, {"GITTAN_HOME": "/var/gittan-data"}, clear=False):
            self.assertEqual(evidence_base_dir(), Path("/var/gittan-data/evidence"))

    def test_store_health_disabled_when_no_store(self):
        health = store_health(base_dir=self.base)
        self.assertFalse(health["enabled"])

    def test_store_health_reports_totals_and_ok_chain(self):
        capture_events(
            [
                _ev("Cursor", "2026-06-18T09:00:00+00:00", "a"),
                _ev("Chrome", "2026-06-18T09:05:00+00:00", "b"),
            ],
            base_dir=self.base,
            captured_at="2026-06-22T10:00:00+00:00",
        )
        health = store_health(base_dir=self.base, today="2026-06-22")
        self.assertTrue(health["enabled"])
        self.assertEqual(health["total_records"], 2)
        self.assertEqual(health["records_captured_today"], 2)
        self.assertEqual(health["last_captured_at"], "2026-06-22T10:00:00+00:00")
        self.assertTrue(health["chain_ok"])
        self.assertEqual(health["per_source"], {"Chrome": 1, "Cursor": 1})
        self.assertEqual(health["retention_span"], "2026-06..2026-06")

    def test_store_health_detects_tampering(self):
        capture_events(
            [_ev("Cursor", "2026-06-18T09:00:00+00:00", "a")],
            base_dir=self.base,
            captured_at="2026-06-22T10:00:00+00:00",
        )
        path = events_dir(self.base) / "2026-06.jsonl"
        rec = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        rec["detail"] = "tampered after the fact"  # content changed, content_hash stale
        path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        health = store_health(base_dir=self.base, today="2026-06-22")
        self.assertFalse(health["chain_ok"])
        self.assertTrue(health["chain_breaks"])


class TestEvidenceDataControls(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "evidence"

    def tearDown(self):
        self._tmp.cleanup()

    def _seed(self):
        capture_events(
            [
                _ev("Cursor", "2026-01-10T09:00:00+00:00", "old"),
                _ev("Cursor", "2026-06-18T09:00:00+00:00", "recent-a"),
                _ev("Cursor", "2026-06-18T09:05:00+00:00", "recent-b"),
            ],
            base_dir=self.base,
            captured_at="2026-06-18T10:00:00+00:00",
        )

    def test_export_writes_all_records(self):
        """export_store writes every seeded record to the destination JSONL file."""
        self._seed()
        dest = Path(self._tmp.name) / "out" / "export.jsonl"
        result = export_store(dest, base_dir=self.base)
        self.assertEqual(result["records"], 3)
        lines = [ln for ln in dest.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)

    def test_export_empty_store(self):
        dest = Path(self._tmp.name) / "out" / "empty.jsonl"
        result = export_store(dest, base_dir=self.base)
        self.assertEqual(result["records"], 0)
        self.assertTrue(dest.exists())
        self.assertEqual(dest.read_text(encoding="utf-8"), "")

    def test_erase_takes_the_commits_still_waiting_to_be_stored(self):
        waiting = self.base.parent / "spool" / "commit-r-abc.json"
        waiting.parent.mkdir(parents=True)
        waiting.write_text("{}", encoding="utf-8")
        self.assertTrue(erase_store(base_dir=self.base)["removed"])
        self.assertFalse(waiting.exists())

    def test_erase_removes_store(self):
        self._seed()
        self.assertTrue(self.base.exists())
        result = erase_store(base_dir=self.base)
        self.assertTrue(result["removed"])
        self.assertFalse(self.base.exists())

    def test_erase_absent_store_is_noop(self):
        result = erase_store(base_dir=self.base)
        self.assertFalse(result["removed"])

    def test_prune_rejects_non_positive_days(self):
        with self.assertRaises(ValueError):
            prune_older_than(0, base_dir=self.base)
        with self.assertRaises(ValueError):
            prune_older_than(-1, base_dir=self.base)

    def test_prune_drops_old_and_rechains(self):
        self._seed()
        # now=2026-06-20, keep 30 days -> 2026-01-10 dropped, June kept.
        result = prune_older_than(30, base_dir=self.base, now=datetime(2026, 6, 20, tzinfo=timezone.utc))
        self.assertEqual(result["removed"], 1)
        self.assertEqual(result["kept"], 2)
        # The emptied January file is gone; June survivors keep a valid chain.
        self.assertFalse((events_dir(self.base) / "2026-01.jsonl").exists())
        health = store_health(base_dir=self.base, today="2026-06-20")
        self.assertTrue(health["chain_ok"])
        self.assertEqual(health["total_records"], 2)


class TestEvidenceReplay(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "evidence"
        capture_events(
            [
                _ev("Cursor", "2026-03-10T09:00:00+00:00", "stored-a"),
                _ev("Cursor", "2026-03-10T09:05:00+00:00", "stored-b"),
            ],
            base_dir=self.base,
            captured_at="2026-03-10T10:00:00+00:00",
        )
        self.win_from = datetime(2026, 3, 1, tzinfo=timezone.utc)
        self.win_to = datetime(2026, 3, 31, tzinfo=timezone.utc)

    def tearDown(self):
        self._tmp.cleanup()

    def test_restores_stored_events_not_present_live(self):
        events, restored = replay_into_events([], self.win_from, self.win_to, base_dir=self.base)
        self.assertEqual(restored, 2)
        self.assertTrue(all(e.get("replayed") for e in events))
        self.assertEqual({e["detail"] for e in events}, {"stored-a", "stored-b"})

    def test_log_lines_that_no_longer_count_are_not_restored(self):
        at = "2026-03-18T03:10:00+00:00"
        restart = "2026-03-18 05:10:00.211 [info]"
        capture_events(
            [
                _ev("Cursor", at, f"shop — {restart} Expanding terminal instance, old id c509"),
                _ev("Cursor", at, f"shop — {restart} [ExtHostShellExec] Probing sandbox support from /work"),
                _ev("Windsurf", at, f"shop — {restart} [ExtHostShellExec] Probing sandbox support from /work"),
                _ev("Cursor", at, f"shop — {restart} Saved offer.py"),
                _ev("Cursor", at, "Probing sandbox support"),
            ],
            base_dir=self.base,
        )
        events, _restored = replay_into_events([], self.win_from, self.win_to, base_dir=self.base)
        self.assertEqual(sorted(e["detail"] for e in events if "stored" not in e["detail"]), ["Probing sandbox support", f"shop — {restart} Saved offer.py"])

    def test_a_folder_named_like_a_log_message_keeps_its_saved_work(self):
        line = "2026-03-18 05:10:00.211 [info] Saved offer.py"
        for source, folder in (("Cursor", "file watcher"), ("Windsurf", "probing sandbox support")):
            capture_events([_ev(source, "2026-03-18T03:10:00+00:00", f"{folder} — {line}")], base_dir=self.base)
        events, _restored = replay_into_events([], self.win_from, self.win_to, base_dir=self.base)
        kept = {e["detail"] for e in events if "stored" not in e["detail"]}
        self.assertEqual(kept, {f"file watcher — {line}", f"probing sandbox support — {line}"})

    def test_replay_preserves_device_provenance(self):
        tagged = _ev("Cursor", "2026-03-10T11:00:00+00:00", "from-phone")
        tagged["source_provenance"] = {"device": "iPhone", "captured_via": "cursor"}
        capture_events([tagged], base_dir=self.base, captured_at="2026-03-10T12:00:00+00:00")
        events, restored = replay_into_events([], self.win_from, self.win_to, base_dir=self.base)
        self.assertGreaterEqual(restored, 1)
        phone = next(e for e in events if e.get("detail") == "from-phone")
        self.assertTrue(phone.get("replayed"))
        self.assertEqual(phone.get("source_provenance"), {"device": "iPhone", "captured_via": "cursor"})

    def test_does_not_duplicate_live_events(self):
        live = [_ev("Cursor", datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc), "stored-a")]
        events, restored = replay_into_events(live, self.win_from, self.win_to, base_dir=self.base)
        self.assertEqual(restored, 1)  # only stored-b is new
        self.assertEqual(len(events), 2)

    def test_alias_source_does_not_duplicate_live_events(self):
        # Stored as legacy Windsurf; live collector now emits Devin Desktop.
        capture_events(
            [
                _ev("Windsurf", "2026-03-10T09:10:00+00:00", "legacy-windsurf"),
            ],
            base_dir=self.base,
            captured_at="2026-03-10T10:00:00+00:00",
        )
        live = [
            _ev(
                "Devin Desktop",
                datetime(2026, 3, 10, 9, 10, tzinfo=timezone.utc),
                "legacy-windsurf",
            ),
            # Keep setUp Cursor rows from restoring so the count is unambiguous.
            _ev("Cursor", datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc), "stored-a"),
            _ev("Cursor", datetime(2026, 3, 10, 9, 5, tzinfo=timezone.utc), "stored-b"),
        ]
        events, restored = replay_into_events(live, self.win_from, self.win_to, base_dir=self.base)
        self.assertEqual(restored, 0)
        matching = [e for e in events if e.get("detail") == "legacy-windsurf"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["source"], "Devin Desktop")
        self.assertFalse(matching[0].get("replayed"))

    def test_gittan_data_repo_commits_are_not_replayed(self):
        capture_events(
            [
                _ev("git-commit", "2026-03-11T02:12:00+00:00", "[.gittan:main] evidence sync"),
                _ev("git-commit", "2026-03-11T02:13:00+00:00", "[.gittan] autocommit"),
                _ev("git-commit", "2026-03-11T09:00:00+00:00", "[timelog-extract:main] fix serve"),
            ],
            base_dir=self.base,
            captured_at="2026-03-11T10:00:00+00:00",
        )
        events, _ = replay_into_events([], self.win_from, self.win_to, base_dir=self.base)
        details = {e["detail"] for e in events}
        self.assertIn("[timelog-extract:main] fix serve", details)
        self.assertFalse(any(d.startswith("[.gittan") for d in details))

    def test_commits_from_a_custom_data_dir_are_not_replayed(self):
        base = Path(self._tmp.name) / "gittan-data" / "evidence"
        capture_events(
            [
                _ev("git-commit", "2026-03-11T02:12:00+00:00", "[gittan-data:main] evidence sync", project="gittan-data"),
                _ev("git-commit", "2026-03-11T09:00:00+00:00", "[timelog-extract:main] fix serve"),
            ],
            base_dir=base,
            captured_at="2026-03-11T10:00:00+00:00",
        )
        events, _ = replay_into_events([], self.win_from, self.win_to, base_dir=base)
        self.assertEqual([e["detail"] for e in events], ["[timelog-extract:main] fix serve"])

    def test_window_filter_excludes_out_of_range(self):
        events, restored = replay_into_events(
            [], datetime(2026, 4, 1, tzinfo=timezone.utc), datetime(2026, 4, 30, tzinfo=timezone.utc), base_dir=self.base
        )
        self.assertEqual(restored, 0)

    def test_maybe_replay_off_does_nothing(self):
        args = SimpleNamespace(shadow_replay="off")
        events = maybe_replay([], args=args, dt_from=self.win_from, dt_to=self.win_to, base_dir=self.base)
        self.assertEqual(events, [])
        self.assertEqual(args.shadow_replay_restored, 0)

    def _auto(self, setting, live=(), **kwargs):
        config = Path(self._tmp.name) / "timelog_projects.json"
        config.write_text(json.dumps({"projects": [], "shadow_log": setting}), encoding="utf-8")
        args = SimpleNamespace(shadow_replay="auto", projects_config=str(config))
        return maybe_replay(list(live), args=args, dt_from=self.win_from, dt_to=self.win_to, base_dir=self.base, **kwargs)

    def test_auto_restores_only_when_the_config_keeps_the_log(self):
        self.assertEqual({e["detail"] for e in self._auto("on")}, {"stored-a", "stored-b"})
        self.assertEqual(self._auto("off"), [])

    def test_auto_leaves_out_hook_commits_and_sources_that_are_switched_off(self):
        capture_events(
            [_ev("git-commit", "2026-03-10T12:00:00+00:00", "[shop:main] by a cloud agent"), _ev("Calendar", "2026-03-10T13:00:00+00:00", "Lunch")],
            base_dir=self.base, captured_at="2026-03-10T14:00:00+00:00",
        )
        events = self._auto("on", collector_status={"Calendar": {"enabled": False}, "Cursor": {"enabled": True}})
        self.assertEqual({e["detail"] for e in events}, {"stored-a", "stored-b"})

    def test_auto_follows_the_chrome_switch_but_not_a_failed_read(self):
        from core.pipeline import _run_collector

        def broken(*_):
            raise PermissionError("locked")

        for minute, source in enumerate(("Chrome", "WordPress", "Lovable (web)")):
            capture_events(
                [_ev(source, f"2026-03-10T12:0{minute}:00+00:00", "a page")],
                base_dir=self.base, captured_at="2026-03-10T14:00:00+00:00",
            )
        web = {"Chrome", "WordPress", "Lovable (web)"}
        off = self._auto("on", collector_status={"Chrome": {"enabled": False}})
        self.assertFalse(web & {e["source"] for e in off})
        _, failed = _run_collector(SimpleNamespace(collector=broken, reason=None), [], None, None)
        read_error = self._auto("on", collector_status={"Chrome": failed, "Cursor": failed})
        self.assertEqual({e["source"] for e in read_error}, web | {"Cursor"})

    def test_a_saved_mail_title_stays_private(self):
        from core.mcp_rules import _title
        from core.truth_payload import _serialize_event

        path = self.base / "events" / "2026-03.jsonl"
        pages = [("Your offer", True), ("Shop admin", False), ("From before", False)]
        for minute, (detail, private) in enumerate(pages):
            row = _ev("Chrome", f"2026-03-10T12:0{minute}:00+00:00", detail)
            capture_events(
                [{**row, "private_title": True} if private else row],
                base_dir=self.base, captured_at="2026-03-10T14:00:00+00:00",
            )
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for rec in lines:
            if rec["detail"] == "From before":  # written by a version that did not keep the flag
                del rec["private_title"]
        path.write_text("".join(json.dumps(rec) + "\n" for rec in lines), encoding="utf-8")
        titles = {e["detail"]: _title(_serialize_event(e)) for e in self._auto("on") if e["source"] == "Chrome"}
        self.assertEqual(titles, {"Your offer": "", "Shop admin": "Shop admin", "From before": ""})

    def test_restored_events_follow_todays_projects(self):
        from core.config import normalize_profile
        from core.domain import classify_project

        profiles = [
            normalize_profile({"name": "atlas-shop", "match_terms": ["atlas studio", "atlas-old"]}),
            normalize_profile({"name": "northwind-web", "match_terms": ["northwind"]}),
        ]
        stored = [
            ("Cursor", "renamed since", "atlas-old"),
            ("Chrome", "shop-prod | Atlas Studio | Supabase", "northwind-web"),
            ("Chrome", "db-main | Supabase", "northwind-web"),
            ("Cursor", "email Atlas Studio about it", "northwind-web"),
            ("Cursor", "nobody's", "gone-project"),
        ]
        rows = []
        for minute, (source, detail, project) in enumerate(stored):
            rows.append({**_ev(source, f"2026-03-10T12:{minute:02d}:00+00:00", detail), "project": project})
        capture_events(rows, base_dir=self.base, captured_at="2026-03-10T14:00:00+00:00")
        events = self._auto("on", profiles=profiles, classify=lambda text, p: classify_project(text, p, "Uncategorized"))
        found = {e["detail"]: e["project"] for e in events}
        self.assertEqual(
            [found[detail] for _, detail, _ in stored],
            ["atlas-shop", "atlas-shop", "northwind-web", "northwind-web", "gone-project"],
        )

    def test_maybe_replay_covers_an_open_window(self):
        # Today is replayed too. The old rule skipped any window ending today,
        # on the grounds that live sources are authoritative — which is false
        # for the case the shadow log exists for. A commit made by a cloud agent
        # has no live source on this machine at all, so refusing to replay it
        # meant the day's work appeared a day late or never.
        args = SimpleNamespace(shadow_replay="on")
        future_to = datetime.now(timezone.utc) + timedelta(days=1)
        events = maybe_replay([], args=args, dt_from=self.win_from, dt_to=future_to, local_tz=timezone.utc, base_dir=self.base)
        self.assertEqual(args.shadow_replay_restored, 2)
        self.assertEqual(len(events), 2)

    def test_an_open_window_does_not_double_count_live_events(self):
        # The guard against double counting is the fingerprint, not the
        # calendar: a live event and its stored record share
        # (source, timestamp, detail) and must collapse to one.
        args = SimpleNamespace(shadow_replay="on")
        live = [
            {
                "source": "Cursor",
                "timestamp": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc),
                "detail": "stored-a",
                "project": "project-alpha",
            }
        ]
        future_to = datetime.now(timezone.utc) + timedelta(days=1)
        events = maybe_replay(
            live, args=args, dt_from=self.win_from, dt_to=future_to,
            local_tz=timezone.utc, base_dir=self.base,
        )
        details = [e.get("detail") for e in events]
        self.assertEqual(details.count("stored-a"), 1)
        self.assertEqual(args.shadow_replay_restored, 1)

    def test_maybe_replay_closed_window_restores(self):
        args = SimpleNamespace(shadow_replay="on")
        events = maybe_replay([], args=args, dt_from=self.win_from, dt_to=self.win_to, local_tz=timezone.utc, base_dir=self.base)
        self.assertEqual(args.shadow_replay_restored, 2)
        self.assertEqual(len(events), 2)


if __name__ == "__main__":
    unittest.main()
