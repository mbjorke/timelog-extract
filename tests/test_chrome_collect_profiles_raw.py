from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from chrome_test_support import EPOCH_DELTA_US, insert_visit, make_chrome_db, make_event

from collectors.chrome import chrome_history_path, chrome_history_paths, collect_chrome


class CollectChromeProfilesAndRawTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.home = Path(self.tmpdir.name)
        chrome_dir = (
            self.home
            / "Library"
            / "Application Support"
            / "Google"
            / "Chrome"
            / "Default"
        )
        chrome_dir.mkdir(parents=True)
        self.db_path = chrome_dir / "History"
        make_chrome_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_collects_from_non_default_chrome_profile(self):
        profile_dir = (
            self.home
            / "Library"
            / "Application Support"
            / "Google"
            / "Chrome"
            / "Profile 1"
        )
        profile_dir.mkdir(parents=True)
        profile_db = profile_dir / "History"
        make_chrome_db(profile_db)
        ts = datetime(2026, 4, 10, 16, 0, tzinfo=timezone.utc)
        insert_visit(profile_db, "https://myproject.io/from-profile-1", "Profile 1 hit", ts)
        results = collect_chrome(
            [{"name": "Proj", "match_terms": ["myproject"]}],
            datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 11, 0, 0, tzinfo=timezone.utc),
            collapse_minutes=0,
            home=self.home,
            epoch_delta_us=EPOCH_DELTA_US,
            classify_project=lambda text, profs: "Proj",
            make_event=make_event,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["detail"], "Profile 1 hit")


    def test_linux_profiles_are_found_on_linux_only(self):
        home = self.home / "other-home"  # without the Mac history from setUp
        made = [
            home / root / profile / "History"
            for root, profile in (
                (".config/google-chrome", "Default"),
                (".config/google-chrome", "Profile 1"),
                (".var/app/com.google.Chrome/config/google-chrome", "Default"),
                ("snap/chromium/common/chromium", "Default"),
            )
        ]
        for path in made:
            path.parent.mkdir(parents=True)
            path.touch()
        with patch("collectors.chrome.sys.platform", "linux"):
            self.assertEqual(chrome_history_paths(home), made)
            self.assertEqual(chrome_history_path(home), made[0])
        with patch("collectors.chrome.sys.platform", "darwin"):
            self.assertEqual(chrome_history_paths(home), [])
            self.assertIn("Library", chrome_history_path(home).parts)

    def test_chrome_history_paths_includes_default_guest_and_sorted_profiles(self):
        chrome_root = self.home / "Library" / "Application Support" / "Google" / "Chrome"
        for dirname in ["Profile 2", "Profile 1", "Guest Profile"]:
            p = chrome_root / dirname
            p.mkdir(parents=True, exist_ok=True)
            make_chrome_db(p / "History")
        paths = chrome_history_paths(self.home)
        names = [path.parent.name for path in paths]
        self.assertEqual(names[0], "Default")
        self.assertIn("Guest Profile", names)
        self.assertEqual(names[1:], sorted(names[1:]))

    def test_include_all_excludes_urls_covered_by_other_collectors(self):
        ts = datetime(2026, 4, 10, 17, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://example.org/ok-page", "Ok", ts)
        insert_visit(self.db_path, "https://claude.ai/chat/abc", "Claude chat", ts)
        insert_visit(self.db_path, "https://gemini.google.com/app/deadbeef", "Gemini", ts)
        results = collect_chrome(
            [{"name": "Proj", "match_terms": ["myproject"]}],
            datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 11, 0, 0, tzinfo=timezone.utc),
            collapse_minutes=0,
            home=self.home,
            epoch_delta_us=EPOCH_DELTA_US,
            classify_project=lambda text, profs: "Proj",
            make_event=make_event,
            include_all=True,
        )
        self.assertEqual(len(results), 1)
        self.assertIn("example.org/ok-page", results[0]["detail"])

    def test_include_all_returns_non_matching_url_rows(self):
        ts = datetime(2026, 4, 10, 17, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://example.org/non-project-page", "Random page", ts)
        results = collect_chrome(
            [{"name": "Proj", "match_terms": ["myproject"]}],
            datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 11, 0, 0, tzinfo=timezone.utc),
            collapse_minutes=0,
            home=self.home,
            epoch_delta_us=EPOCH_DELTA_US,
            classify_project=lambda text, profs: "Proj",
            make_event=make_event,
            include_all=True,
        )
        self.assertEqual(len(results), 1)
        self.assertIn("example.org/non-project-page", results[0]["detail"])

    def test_include_all_can_filter_by_url_substring(self):
        ts = datetime(2026, 4, 10, 18, 0, tzinfo=timezone.utc)
        insert_visit(self.db_path, "https://example.org/alpha", "Alpha", ts)
        insert_visit(self.db_path, "https://example.org/beta", "Beta", ts)
        results = collect_chrome(
            [{"name": "Proj", "match_terms": ["none"]}],
            datetime(2026, 4, 10, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 11, 0, 0, tzinfo=timezone.utc),
            collapse_minutes=0,
            home=self.home,
            epoch_delta_us=EPOCH_DELTA_US,
            classify_project=lambda text, profs: "Proj",
            make_event=make_event,
            include_all=True,
            contains_url="alpha",
        )
        self.assertEqual(len(results), 1)
        self.assertIn("example.org/alpha", results[0]["detail"])


if __name__ == "__main__":
    unittest.main()

