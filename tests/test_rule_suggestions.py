"""Tests for A/B uncategorized rule suggestions, preview impact, and apply flow."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.config import (
    apply_rule_to_project,
    backup_projects_config_if_exists,
    load_projects_config_payload,
    save_projects_config_payload,
)
from core.rule_suggestions import (
    ab_suggestions_state_path,
    preview_suggestion_impact,
    split_ab_suggestions,
    write_suggestions_state,
)
from core.uncategorized_review import UncategorizedCluster, build_uncategorized_clusters


def _prof(name: str, terms: list[str], urls: list[str] | None = None):
    return {
        "name": name,
        "match_terms": sorted({t.lower() for t in terms + [name] if t}),
        "tracked_urls": list(urls or []),
        "enabled": True,
        "email": "",
        "customer": name,
        "invoice_title": "",
        "invoice_description": "",
    }


class RuleSuggestionsABSplitTests(unittest.TestCase):
    def test_b_is_superset_and_b_has_extra_medium_terms(self):
        clusters = [
            UncategorizedCluster(
                key="u:acme-app.example:Chrome",
                rule_type="tracked_urls",
                rule_value="acme-app.example",
                source="Chrome",
                count=2,
                samples=["https://acme-app.example/a", "https://acme-app.example/b"],
            ),
            UncategorizedCluster(
                key="m:zeta:Cursor",
                rule_type="match_terms",
                rule_value="zeta",
                source="Cursor",
                count=2,
                samples=["zeta one", "zeta two"],
            ),
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")

        keys_a = {(r.rule_type, r.rule_value) for r in opt_a}
        keys_b = {(r.rule_type, r.rule_value) for r in opt_b}
        self.assertTrue(keys_a.issubset(keys_b))
        self.assertGreater(len(opt_b), len(opt_a))
        self.assertIn(("tracked_urls", "acme-app.example"), keys_a)
        # Repeated 4-letter term: medium bucket → B only, not A (safe needs len≥8 or strong shape)
        self.assertIn(("match_terms", "zeta"), keys_b)
        self.assertNotIn(("match_terms", "zeta"), keys_a)

    def test_filters_meta_noise_match_terms_from_broad_suggestions(self):
        clusters = [
            UncategorizedCluster(
                key="m:commit:TIMELOG.md",
                rule_type="match_terms",
                rule_value="commit",
                source="TIMELOG.md",
                count=9,
                samples=["- Commit: docs cleanup", "- Commit: release prep"],
            ),
            UncategorizedCluster(
                key="m:checkoutsuccess:Chrome",
                rule_type="match_terms",
                rule_value="checkoutsuccess",
                source="Chrome",
                count=2,
                samples=["https://example.com/CheckoutSuccess", "CheckoutSuccess page"],
            ),
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")
        keys_a = {(r.rule_type, r.rule_value) for r in opt_a}
        keys_b = {(r.rule_type, r.rule_value) for r in opt_b}
        self.assertNotIn(("match_terms", "commit"), keys_a)
        self.assertNotIn(("match_terms", "commit"), keys_b)
        self.assertIn(("match_terms", "checkoutsuccess"), keys_b)

    def test_sanitizes_tracked_url_with_control_char_noise(self):
        clusters = [
            UncategorizedCluster(
                key="u:atlas-shop-noise:Lovable (desktop)",
                rule_type="tracked_urls",
                rule_value="atlas-shop.example\x014:e",
                source="Lovable (desktop)",
                count=1,
                samples=["storage signal — https://atlas-shop.example\x014:e"],
            )
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")
        keys_a = {(r.rule_type, r.rule_value) for r in opt_a}
        keys_b = {(r.rule_type, r.rule_value) for r in opt_b}
        self.assertIn(("tracked_urls", "atlas-shop.example"), keys_a)
        self.assertIn(("tracked_urls", "atlas-shop.example"), keys_b)

    def test_ignores_match_term_clusters_from_timelog_source(self):
        clusters = [
            UncategorizedCluster(
                key="m:changelog:TIMELOG.md",
                rule_type="match_terms",
                rule_value="changelog",
                source="TIMELOG.md",
                count=3,
                samples=["- Commit: update changelog"],
            )
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")
        self.assertEqual(opt_a, [])
        self.assertEqual(opt_b, [])

    def test_rejects_multi_tenant_tracked_url_hosts_from_suggestions(self):
        clusters = [
            UncategorizedCluster(
                key="u:gemini.google.com:Gemini (web)",
                rule_type="tracked_urls",
                rule_value="gemini.google.com",
                source="Gemini (web)",
                count=2,
                samples=[
                    "gemini/app/abc123… — Project chat",
                    "gemini/app/def456… — Another chat",
                ],
            ),
            UncategorizedCluster(
                key="u:claude.ai:Claude.ai (web)",
                rule_type="tracked_urls",
                rule_value="claude.ai",
                source="Claude.ai (web)",
                count=1,
                samples=["chat/abc123… — Claude chat"],
            ),
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")
        keys_a = {(r.rule_type, r.rule_value) for r in opt_a}
        keys_b = {(r.rule_type, r.rule_value) for r in opt_b}
        self.assertNotIn(("tracked_urls", "gemini.google.com"), keys_a)
        self.assertNotIn(("tracked_urls", "gemini.google.com"), keys_b)
        self.assertNotIn(("tracked_urls", "claude.ai"), keys_a)
        self.assertNotIn(("tracked_urls", "claude.ai"), keys_b)

    def test_allows_specific_multi_tenant_tracked_urls(self):
        clusters = [
            UncategorizedCluster(
                key="u:claude.ai/chat/project-alpha:Claude.ai (web)",
                rule_type="tracked_urls",
                rule_value="claude.ai/chat/project-alpha",
                source="Claude.ai (web)",
                count=2,
                samples=[
                    "chat/project-alpha… — Project chat",
                    "chat/project-alpha… — Follow-up",
                ],
            ),
        ]
        profiles = [_prof("Target", ["target"])]
        opt_a, opt_b = split_ab_suggestions(clusters, profiles, "Target")
        keys = {(r.rule_type, r.rule_value) for r in opt_a + opt_b}
        self.assertIn(("tracked_urls", "claude.ai/chat/project-alpha"), keys)


class RuleSuggestionsPreviewTests(unittest.TestCase):
    def test_preview_counts_events_and_hours(self):
        tz = timezone.utc
        ts1 = datetime(2026, 4, 10, 9, 0, tzinfo=tz)
        ts2 = datetime(2026, 4, 10, 9, 30, tzinfo=tz)
        uncategorized_events = [
            {
                "source": "Chrome",
                "detail": "https://client-only.example/tasks",
                "project": "Uncategorized",
                "timestamp": ts1,
            },
            {
                "source": "Chrome",
                "detail": "https://client-only.example/tasks more",
                "project": "Uncategorized",
                "timestamp": ts2,
            },
        ]
        profiles = [_prof("Client", ["client"])]
        clusters = build_uncategorized_clusters(uncategorized_events, max_clusters=10, samples_per_cluster=2)
        opt_a, _opt_b = split_ab_suggestions(clusters, profiles, "Client")
        self.assertTrue(any(r.rule_type == "tracked_urls" for r in opt_a))

        me, hours, delta = preview_suggestion_impact(
            uncategorized_events,
            profiles,
            "Client",
            opt_a,
            gap_minutes=15,
            min_session_minutes=15,
            min_session_passive_minutes=5,
            exclude_keywords=[],
        )
        self.assertEqual(me, 2)
        self.assertEqual(hours, 0.0)
        self.assertEqual(delta, -2)


class ApplySuggestionsBackupTests(unittest.TestCase):
    def test_backup_and_apply_from_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "timelog_projects.json"
            payload = {"projects": [_prof("Acme", ["acme"])]}
            save_projects_config_payload(cfg, payload)

            opt_preview = {
                "A": {
                    "rules": [
                        {
                            "rule_type": "match_terms",
                            "rule_value": "special-token",
                            "cluster_count": 2,
                            "source": "Cursor",
                            "samples": ["a", "b"],
                            "note": "test",
                        }
                    ],
                    "preview": {"matched_events": 1, "matched_hours": 0.5, "uncategorized_delta": -1},
                },
                "B": {
                    "rules": [],
                    "preview": {"matched_events": 0, "matched_hours": 0.0, "uncategorized_delta": 0},
                },
            }
            state_path = ab_suggestions_state_path(cfg)
            write_suggestions_state(
                state_path,
                projects_config=str(cfg),
                target_project="Acme",
                uncategorized_total=3,
                option_previews=opt_preview,
            )

            from core.rule_suggestions import rules_from_state_option

            state = json.loads(state_path.read_text(encoding="utf-8"))
            rules = rules_from_state_option(state, "A")
            self.assertEqual(len(rules), 1)

            backup = backup_projects_config_if_exists(cfg)
            self.assertIsNotNone(backup)
            self.assertTrue(backup.is_file())

            loaded = load_projects_config_payload(cfg)
            for suggestion in rules:
                apply_rule_to_project(
                    loaded,
                    project_name=state["target_project"],
                    rule_type=suggestion.rule_type,
                    rule_value=suggestion.rule_value,
                )
            save_projects_config_payload(cfg, loaded)

            final = load_projects_config_payload(cfg)
            acme = final["projects"][0]
            self.assertIn("special-token", acme["match_terms"])


if __name__ == "__main__":
    unittest.main()
