"""Tests for proportional project-hour allocation."""

import unittest
from datetime import datetime, timedelta, timezone

from core.domain import compute_sessions, session_duration_hours
from core.project_hours import allocate_session_hours_by_project, event_attribution_weight
from core.sources import AI_SOURCES, session_is_presence_signal_only


class ProjectHoursTests(unittest.TestCase):
    def test_high_signal_worklog_not_whole_chrome_session(self):
        base = datetime(2026, 6, 11, 9, 0, tzinfo=timezone.utc)
        events = [
            {"source": "Chrome", "project": "financing-portal", "detail": "tab", "local_ts": base},
            {"source": "Chrome", "project": "financing-portal", "detail": "tab2", "local_ts": base},
            {
                "source": "Worklog (TIMELOG.md)",
                "project": "financing-portal",
                "detail": "commit",
                "local_ts": base,
            },
            {
                "source": "GitHub",
                "project": "timelog-extract",
                "detail": "push",
                "local_ts": base.replace(minute=30),
            },
        ]
        split = allocate_session_hours_by_project(
            events,
            1.0,
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        self.assertAlmostEqual(sum(split.values()), 1.0, places=2)
        self.assertGreater(split["timelog-extract"], 0.0)
        self.assertLess(split["financing-portal"], 1.0)

    def test_mixed_composer_and_worklog_capped_to_session_wall_clock(self):
        """Overlapping high-signal spans must not exceed one session's wall-clock hours."""
        session_start = datetime(2026, 6, 11, 8, 44, tzinfo=timezone.utc)
        session_end = datetime(2026, 6, 11, 20, 23, tzinfo=timezone.utc)
        events = []
        cursor_ts = datetime(2026, 6, 11, 9, 22, tzinfo=timezone.utc)
        while cursor_ts <= session_end:
            events.append(
                {
                    "source": "Cursor",
                    "project": "timelog-extract",
                    "detail": "Freelance bridge dashboard development",
                    "local_ts": cursor_ts,
                    "anchors": {"label": "freelance bridge dashboard development"},
                }
            )
            cursor_ts += timedelta(minutes=14)
        events.extend(
            [
                {
                    "source": "Worklog (TIMELOG.md)",
                    "project": "financing-portal",
                    "detail": "commit",
                    "local_ts": datetime(2026, 6, 11, 9, 0, tzinfo=timezone.utc),
                },
                {
                    "source": "Worklog (TIMELOG.md)",
                    "project": "financing-portal",
                    "detail": "commit2",
                    "local_ts": datetime(2026, 6, 11, 11, 29, tzinfo=timezone.utc),
                },
                {
                    "source": "Lovable (desktop)",
                    "project": "financing-portal",
                    "detail": "storage signal",
                    "local_ts": datetime(2026, 6, 11, 19, 49, tzinfo=timezone.utc),
                },
            ]
        )
        session_hours = session_duration_hours(
            events,
            session_start,
            session_end,
            15,
            5,
            AI_SOURCES,
        )
        split = allocate_session_hours_by_project(
            events,
            session_hours,
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        self.assertLessEqual(sum(split.values()), session_hours + 0.02)
        self.assertGreater(split["timelog-extract"], split["financing-portal"])
        self.assertLess(split["financing-portal"], 2.0)

    def test_cli_heavy_session_remainder_goes_to_dominant_project(self):
        """Claude Code CLI is below high-signal floor but should claim session slack."""
        session_start = datetime(2026, 6, 15, 12, 31, tzinfo=timezone.utc)
        session_end = datetime(2026, 6, 15, 15, 34, tzinfo=timezone.utc)
        events = []
        ts = session_start
        while ts <= session_end:
            events.append(
                {
                    "source": "Claude Code CLI",
                    "project": "timelog-extract",
                    "detail": "diagnostic work",
                    "local_ts": ts,
                }
            )
            ts += timedelta(minutes=2)
        events.append(
            {
                "source": "Cursor (agent)",
                "project": "akturo",
                "detail": "Trial handling · 7 turns",
                "local_ts": datetime(2026, 6, 15, 12, 40, tzinfo=timezone.utc),
                "anchors": {"label": "trial handling"},
            }
        )
        session_hours = session_duration_hours(events, session_start, session_end, 15, 5, AI_SOURCES)
        split = allocate_session_hours_by_project(
            events,
            session_hours,
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        self.assertAlmostEqual(sum(split.values()), session_hours, places=2)
        self.assertGreater(split["timelog-extract"], split.get("akturo", 0.0) * 3)

    def test_label_anchor_gets_high_weight(self):
        self.assertGreater(
            event_attribution_weight(
                {
                    "source": "Cursor",
                    "project": "timelog-extract",
                    "detail": "Bridge dashboard",
                    "anchors": {"label": "bridge dashboard"},
                }
            ),
            event_attribution_weight({"source": "Chrome", "project": "timelog-extract", "detail": "docs"}),
        )

    def test_wordpress_weight_above_chrome_below_github(self):
        self.assertGreater(
            event_attribution_weight({"source": "WordPress", "project": "acme-news", "detail": "wp-admin"}),
            event_attribution_weight({"source": "Chrome", "project": "acme-news", "detail": "tab"}),
        )
        self.assertLess(
            event_attribution_weight({"source": "WordPress", "project": "acme-news", "detail": "wp-admin"}),
            event_attribution_weight({"source": "GitHub", "project": "acme-news", "detail": "push"}),
        )
        self.assertLess(
            event_attribution_weight({"source": "Lovable (desktop)", "project": "x", "detail": "ping"}),
            5.0,
        )
        self.assertGreater(
            event_attribution_weight({"source": "Lovable (desktop)", "project": "x", "detail": "ping"}),
            event_attribution_weight({"source": "Lovable (web)", "project": "x", "detail": "lovable.dev"}),
        )
        self.assertGreater(
            event_attribution_weight({"source": "Lovable (web)", "project": "x", "detail": "lovable.dev"}),
            event_attribution_weight({"source": "Chrome", "project": "x", "detail": "tab"}),
        )

    def test_wordpress_dense_session_beats_lone_lovable_ping(self):
        """WordPress sub-span owns the block; Lovable cache hit must not steal half."""
        session_start = datetime(2026, 7, 9, 13, 20, tzinfo=timezone.utc)
        session_end = datetime(2026, 7, 9, 14, 38, tzinfo=timezone.utc)
        events = [
            {
                "source": "Lovable (desktop)",
                "project": "client-alpha",
                "detail": "client-alpha — demo project",
                "local_ts": session_start,
            },
        ]
        ts = datetime(2026, 7, 9, 13, 33, tzinfo=timezone.utc)
        while ts <= session_end:
            events.append(
                {
                    "source": "WordPress",
                    "project": "acme-news",
                    "detail": "Dashboard ‹ Acme News — WordPress",
                    "local_ts": ts,
                }
            )
            ts += timedelta(minutes=5)
        session_hours = session_duration_hours(
            events, session_start, session_end, 15, 5, AI_SOURCES
        )
        split = allocate_session_hours_by_project(
            events,
            session_hours,
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        self.assertAlmostEqual(sum(split.values()), session_hours, places=2)
        self.assertGreater(split["acme-news"], split.get("client-alpha", 0.0) * 4)
        self.assertLessEqual(split.get("client-alpha", 0.0), 0.25)

    def test_messenger_ping_does_not_equal_split_wordpress_block(self):
        """A short Messenger Chrome event must not take an equal share of a WP session."""
        session_start = datetime(2026, 7, 9, 7, 17, tzinfo=timezone.utc)
        session_end = datetime(2026, 7, 9, 8, 1, tzinfo=timezone.utc)
        events = [
            {
                "source": "Chrome",
                "project": "client-alpha",
                "detail": "(1) Client Alpha | Messenger",
                "local_ts": session_start,
            },
        ]
        ts = datetime(2026, 7, 9, 7, 25, tzinfo=timezone.utc)
        while ts <= session_end:
            events.append(
                {
                    "source": "WordPress",
                    "project": "acme-news",
                    "detail": "Plugins ‹ Acme News — WordPress",
                    "local_ts": ts,
                }
            )
            ts += timedelta(minutes=4)
        session_hours = session_duration_hours(
            events, session_start, session_end, 15, 5, AI_SOURCES
        )
        split = allocate_session_hours_by_project(
            events,
            session_hours,
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=15,
            min_session_passive_minutes=5,
        )
        self.assertGreater(split["acme-news"], split.get("client-alpha", 0.0) * 3)
        self.assertLessEqual(split.get("client-alpha", 0.0), 0.3)

    def test_session_duration_with_ai_sources(self):
        base = datetime(2026, 6, 11, 8, 0, tzinfo=timezone.utc)
        end = base + timedelta(minutes=30)
        events = [{"source": "Chrome", "project": "financing-portal", "detail": "x"}]
        hours = session_duration_hours(events, base, end, 15, 5, AI_SOURCES)
        self.assertAlmostEqual(hours, 0.5, places=3)

    def test_browser_dedupe_keeps_full_detail_with_middle_dot(self):
        """Titles that share a prefix before `` · `` must not collapse into one weight."""
        events = [
            {"source": "WordPress", "project": "acme-news", "detail": "Docs · Page A"},
            {"source": "WordPress", "project": "acme-news", "detail": "Docs · Page B"},
            {"source": "WordPress", "project": "other-site", "detail": "Home"},
        ]
        # No duration fn → weighted path (exercises browser dedupe keys).
        split = allocate_session_hours_by_project(events, 1.0)
        self.assertAlmostEqual(split["acme-news"], 2.0 / 3.0, places=3)
        self.assertAlmostEqual(split["other-site"], 1.0 / 3.0, places=3)

    def test_subspan_uses_configured_gap_minutes(self):
        """Per-project sub-spans must honor gap_minutes, not a hardcoded 15."""
        base = datetime(2026, 7, 9, 10, 0, tzinfo=timezone.utc)
        events = [
            {"source": "WordPress", "project": "acme-news", "detail": "a", "local_ts": base},
            {
                "source": "WordPress",
                "project": "other-site",
                "detail": "b",
                "local_ts": base + timedelta(minutes=20),
            },
            {
                "source": "WordPress",
                "project": "acme-news",
                "detail": "c",
                "local_ts": base + timedelta(minutes=40),
            },
        ]
        session_hours = 40.0 / 60.0
        common = dict(
            session_duration_hours_fn=session_duration_hours,
            min_session_minutes=5,
            min_session_passive_minutes=5,
        )
        split_tight = allocate_session_hours_by_project(
            events, session_hours, gap_minutes=15, **common
        )
        split_wide = allocate_session_hours_by_project(
            events, session_hours, gap_minutes=60, **common
        )
        self.assertAlmostEqual(sum(split_tight.values()), session_hours, places=2)
        self.assertAlmostEqual(sum(split_wide.values()), session_hours, places=2)
        # 40 min between acme events: gap=15 splits them; gap=60 joins → different share.
        self.assertNotAlmostEqual(
            split_tight.get("acme-news", 0.0),
            split_wide.get("acme-news", 0.0),
            places=2,
        )

    def test_chats_without_a_project_never_change_a_customers_hours(self):
        base = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)

        def event(minute, source, project, label=""):
            anchors = {"anchors": {"label": label}} if label else {}
            return {"source": source, "project": project, "detail": "x", "local_ts": base + timedelta(minutes=minute), **anchors}

        def hours_of(events):
            total = {}
            for start, end, chunk in compute_sessions(events):
                hours = session_duration_hours(chunk, start, end, 15, 5, AI_SOURCES)
                split = allocate_session_hours_by_project(chunk, hours, session_duration_hours_fn=session_duration_hours)
                self.assertAlmostEqual(sum(split.values()), hours)
                for project, share in split.items():
                    total[project] = total.get(project, 0.0) + share
            return total

        work = [event(m, "Cursor/Grok (cloud)", "portal", "Fix login") for m in (0, 10, 60, 70)]
        work += [event(m, "GitHub", "bakery") for m in (20, 24)]
        chats = [event(m, "Grok Bot", "Uncategorized", "Helper") for m in range(5, 120, 7)]
        alone, beside = hours_of(work), hours_of(work + chats)
        loose = beside.pop("Uncategorized")
        self.assertEqual(set(alone), set(beside))
        for project, hours in alone.items():
            self.assertAlmostEqual(beside[project], hours)
        self.assertGreater(loose, 0.5)

        sorted_by_hand = [{**chat, "project": "bakery"} for chat in chats]
        self.assertGreater(hours_of(work + sorted_by_hand)["bakery"], alone["bakery"])

        # The web view gives a customer the whole session, so that must not grow either.
        def spans(events):
            return [(s, e, session_duration_hours(c, s, e, 15, 5, AI_SOURCES)) for s, e, c in compute_sessions(events)
                    if any(event["project"] != "Uncategorized" for event in c)]

        self.assertEqual(spans(work + chats), spans(work))
        visit = [event(0, "WordPress", "bakery")]  # a shorter least time than a chat has
        self.assertEqual(spans(visit + chats[:1]), spans(visit))

    def test_a_chat_without_a_project_never_makes_presence_billable(self):
        tab = {"source": "Lovable (desktop)", "project": "bakery"}
        chat = {"source": "Grok Bot", "project": "Uncategorized"}
        self.assertTrue(session_is_presence_signal_only([tab, chat]))
        self.assertFalse(session_is_presence_signal_only([{**tab, "project": "Uncategorized"}, chat]))

    def test_chats_without_a_project_make_sessions_of_their_own(self):
        base = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)

        def event(minute, source, project="Uncategorized"):
            return {"source": source, "project": project, "local_ts": base + timedelta(minutes=minute), "n": minute}

        def minutes(*events):
            return [[e["n"] for e in chunk] for _start, _end, chunk in compute_sessions(list(events))]

        chats = [event(m, "Grok Bot") for m in (0, 10, 20, 45, 55, 65)]
        tabs = [event(m, "Chrome") for m in (5, 100)]
        self.assertEqual(minutes(*chats, *tabs), [[0, 5, 10, 20], [45, 55, 65], [100]])
        # Explicit blocks stay apart, as they do without chats.
        blocks = [
            {**event(200, "Calendar", "portal"), "span_end": base + timedelta(minutes=260)},
            {**event(265, "Calendar"), "span_end": base + timedelta(minutes=320)},
        ]
        self.assertEqual(minutes(*blocks, chats[0]), [[0], [200], [265]])
        # Close to other work they are listed in it; none of them bridges it.
        self.assertEqual(minutes(*chats, *tabs, event(32, "GitHub", "portal")), [[0, 5, 10], [20, 32, 45], [55, 65], [100]])


if __name__ == "__main__":
    unittest.main()
