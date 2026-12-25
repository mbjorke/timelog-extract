"""Tests for multi-tenant tracked_urls policy helpers."""

from __future__ import annotations

import unittest

from core.domain import classify_project
from core.tracked_url_policy import is_multi_tenant_tracked_url_host, is_over_broad_tracked_url


class TrackedUrlPolicyTests(unittest.TestCase):
    def test_multi_tenant_host_detection(self):
        self.assertTrue(is_multi_tenant_tracked_url_host("gemini.google.com"))
        self.assertTrue(is_multi_tenant_tracked_url_host("https://claude.ai/chat/abc"))
        self.assertFalse(is_multi_tenant_tracked_url_host("github.com/org/repo"))

    def test_over_broad_host_only_and_app_prefix(self):
        self.assertTrue(is_over_broad_tracked_url("gemini.google.com"))
        self.assertTrue(is_over_broad_tracked_url("claude.ai"))
        self.assertTrue(is_over_broad_tracked_url("gemini.google.com/app"))
        self.assertTrue(is_over_broad_tracked_url("claude.ai/chat"))

    def test_specific_chat_urls_are_allowed(self):
        self.assertFalse(is_over_broad_tracked_url("gemini.google.com/app/abc123"))
        self.assertFalse(is_over_broad_tracked_url("claude.ai/chat/specific-id"))
        self.assertFalse(is_over_broad_tracked_url("claude.ai/project_name"))
        self.assertFalse(is_over_broad_tracked_url("github.com/org/repo"))

    def test_schemeless_query_does_not_bypass_over_broad_check(self):
        self.assertTrue(is_over_broad_tracked_url("gemini.google.com/app?utm=1"))
        self.assertFalse(is_over_broad_tracked_url("gemini.google.com/app/abc123?utm=1"))

    def test_shared_tools_are_broad_until_they_name_one_thing(self):
        for url in (
            "supabase.com/dashboard", "https://supabase.com/dashboard/projects", "docs.google.com/document/u/0",
            "google.com/search", "github.com/login/oauth", "claude.ai/design", "lovable.dev/projects", "toggl.com",
        ):
            self.assertTrue(is_over_broad_tracked_url(url), url)
        for url in (
            "supabase.com/dashboard/project/abc", "docs.google.com/document/d/1AbC", "google.com/search?q=atlas",
            "github.com/atlas", "github.com/design/home", "dashboard.stripe.com/acct_1", "atlas.atlassian.net",
            "mail.google.com/mail/u/0/#label/atlas", "atlas.example/dashboard",
        ):
            self.assertFalse(is_over_broad_tracked_url(url), url)

    def test_a_customers_name_in_the_title_beats_another_projects_shared_tool(self):
        profiles = [
            {"name": "northwind-web", "match_terms": ["northwind"], "tracked_urls": ["supabase.com/dashboard"]},
            {"name": "atlas-shop", "match_terms": ["atlas studio"], "tracked_urls": []},
        ]
        url = "https://supabase.com/dashboard/project/abc"
        self.assertEqual(classify_project(f"{url} shop-prod | Atlas Studio | Supabase", profiles, "none"), "atlas-shop")
        self.assertEqual(classify_project(f"{url} db-main | Supabase", profiles, "none"), "northwind-web")


if __name__ == "__main__":
    unittest.main()
