"""`/__gittan/toggl-entries`: the person's own Toggl entries, read-only."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from datetime import date
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from core import bridge_toggl_entries as route
from core.bridge_reported import BadRequest

WEEK = {"from": "2026-12-14", "to": "2026-12-20"}


def raw(start: str, duration: int, **more) -> dict:
    return {"id": 1, "start": start, "duration": duration, "description": "secret words", "tags": None, **more}


class TogglEntriesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "timelog_projects.json"
        self.config.write_text(
            json.dumps({"projects": [{"name": "brewery-site", "match_terms": ["brewery"], "toggl_project_id": 8002}]}),
            encoding="utf-8",
        )
        env = patch.dict(os.environ, {"TOGGL_API_TOKEN": "t", "TZ": "UTC-2", "GITTAN_HOME": self.tmp.name})
        env.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(env.stop)
        route.clear_toggl_cache()
        self.addCleanup(route.clear_toggl_cache)
        self.requests: list = []
        self.answer = []
        opener = patch.object(route.toggl, "urlopen", self._open)
        opener.start()
        self.addCleanup(opener.stop)

    def _open(self, req, timeout=0):
        self.requests.append(req)
        if isinstance(self.answer, Exception):
            raise self.answer
        return io.BytesIO(json.dumps(self.answer).encode())

    def ask(self, **more) -> dict:
        return route.toggl_entries({**WEEK, **more}, self.config)

    def http_error(self, code: int, **headers) -> HTTPError:
        msg = Message()
        for k, v in headers.items():
            msg[k.replace("_", "-")] = v
        return HTTPError("https://api.track.toggl.com", code, "", msg, io.BytesIO(b""))

    def test_entry_is_on_the_persons_clock_and_without_its_text(self):
        self.answer = [raw("2026-12-14T07:00:00+00:00", 5400, project_id=8002, project_name="Brewery", client_name="Brewery Ltd")]
        out = self.ask()
        self.assertTrue(out["ok"])
        self.assertEqual(
            out["data"]["entries"],
            [{"start": "2026-12-14T09:00:00", "end": "2026-12-14T10:30:00", "seconds": 5400, "running": False,
              "project": "Brewery", "client": "Brewery Ltd", "fromGittan": False, "gittanProjects": ["brewery-site"]}],
        )
        self.assertNotIn("secret", json.dumps(out))
        self.assertEqual([r.get_method() for r in self.requests], ["GET"])

    def test_running_deleted_and_posted_by_gittan(self):
        self.answer = [
            raw("2026-12-16T08:00:00Z", -1),
            raw("2026-12-15T08:00:00Z", 60, server_deleted_at="2026-12-15T09:00:00Z"),
            raw("2026-12-15T07:00:00Z", 3600, tags=["gittan", "gittan:8002:2026-12-15"]),
        ]
        first, second = self.ask()["data"]["entries"]
        self.assertTrue(first["fromGittan"])
        self.assertTrue(second["running"])
        self.assertGreater(second["seconds"], 0)

    def test_only_entries_touching_the_days(self):
        # 23:00 on the 13th to 01:00 on the 14th, local time, and one from the day after the window.
        self.answer = [raw("2026-12-13T21:00:00Z", 7200), raw("2026-12-20T23:00:00Z", 3600), raw("2026-12-13T08:00:00Z", 3600)]
        self.assertEqual([e["start"] for e in self.ask()["data"]["entries"]], ["2026-12-13T23:00:00"])

    def test_a_period_already_read_asks_nothing(self):
        self.ask()
        self.ask(**{"from": "2026-12-16", "to": "2026-12-16"})
        self.ask(refresh=True)
        self.assertEqual(len(self.requests), 1)
        with patch.object(route, "monotonic", lambda: time.monotonic() + 61):
            self.ask()
            self.assertEqual(len(self.requests), 1)
            self.ask(refresh=True)
        self.assertEqual(len(self.requests), 2)

    def test_another_key_never_sees_the_first_ones_entries(self):
        self.answer = [raw("2026-12-14T07:00:00Z", 60)]
        self.ask()
        self.answer = []
        with patch.dict(os.environ, {"TOGGL_API_TOKEN": "other"}):
            self.assertEqual(self.ask()["data"]["entries"], [])

    def test_quota_stops_further_requests(self):
        self.answer = self.http_error(402, X_Toggl_Quota_Resets_In="1200")
        self.assertEqual(self.ask()["data"], {"code": "quota", "retryAfterSeconds": 1200, "httpStatus": 402})
        self.assertEqual(self.ask()["data"]["code"], "quota")
        self.assertEqual(len(self.requests), 1)

    def test_failures_have_a_code(self):
        for error, code in ((self.http_error(403), "rejected"), (self.http_error(503), "unreachable"), (URLError("no route"), "unreachable"), (IncompleteRead(b"["), "unreachable")):
            self.answer = error
            self.assertEqual(self.ask()["data"]["code"], code)
        self.answer = {"not": "a list"}
        self.assertEqual(self.ask()["data"]["code"], "unreachable")

    def refuse_before(self, first: str):
        def answer(req, timeout=0):
            self.requests.append(req)
            if parse_qs(urlsplit(req.full_url).query)["start_date"][0] < first:
                body = io.BytesIO(json.dumps(f"start_date must not be earlier than {first}").encode())
                raise HTTPError(req.full_url, 400, "Bad Request", Message(), body)
            return io.BytesIO(json.dumps([raw("2026-12-14T07:00:00Z", 3600)]).encode())

        return patch.object(route.toggl, "urlopen", answer)

    def test_days_toggl_no_longer_hands_out(self):
        with self.refuse_before("2026-12-14"):  # that day is cut short on a clock east of UTC
            for _ in range(2):
                self.assertEqual(self.ask(), {"ok": False, "data": {"code": "too_old", "availableFrom": "2026-12-15"}})
        self.assertEqual(len(self.requests), 1)

    def test_only_the_margin_is_too_old(self):
        with self.refuse_before("2026-12-13"):
            self.assertEqual(len(self.ask()["data"]["entries"]), 1)
        self.assertEqual(len(self.requests), 2)

    def test_a_refusal_in_other_words(self):
        self.answer = self.http_error(400)
        days = {"from": "2020-07-20", "to": "2020-07-25"}
        self.assertEqual(route.toggl_entries(days, self.config)["data"], {"code": "too_old"})
        self.answer = self.http_error(400)
        today = date.today().isoformat()
        self.assertEqual(route.toggl_entries({"from": today, "to": today}, self.config)["data"], {"code": "unreachable", "httpStatus": 400})

    def test_asks_far_enough_back_for_a_night_east_of_utc(self):
        # Starts 12 December in UTC, ends 00:30 on the 14th at UTC+13.
        self.answer = [raw("2026-12-12T23:30:00Z", 12 * 3600)]
        with patch.dict(os.environ, {"TZ": "UTC-13"}):
            time.tzset()
            entries = self.ask(**{"from": "2026-12-14", "to": "2026-12-14"})["data"]["entries"]
        self.assertEqual([e["end"] for e in entries], ["2026-12-14T00:30:00"])
        self.assertIn("start_date=2026-12-12&end_date=2026-12-16", self.requests[0].full_url)

    def test_a_changed_clock_reads_again(self):
        self.answer = [raw("2026-12-14T07:00:00Z", 60)]
        self.ask()
        with patch.dict(os.environ, {"TZ": "UTC-3"}):
            time.tzset()
            entries = self.ask()["data"]["entries"]
        self.assertEqual(entries[0]["start"], "2026-12-14T10:00:00")
        self.assertEqual(len(self.requests), 2)

    def test_a_full_answer_is_read_in_halves(self):
        everything = [raw(f"2026-12-{day}T07:00:00Z", 60, id=day) for day in range(14, 20)]

        def capped(req, timeout=0):
            self.requests.append(req)
            query = parse_qs(urlsplit(req.full_url).query)
            first, last = query["start_date"][0], query["end_date"][0]
            found = [e for e in everything if first <= e["start"][:10] <= last]
            return io.BytesIO(json.dumps(found[:4]).encode())

        with patch.object(route, "MAX_ENTRIES", 4), patch.object(route.toggl, "urlopen", capped):
            entries = self.ask()["data"]["entries"]
        self.assertEqual([e["start"][8:10] for e in entries], ["14", "15", "16", "17", "18", "19"])

    def test_a_day_too_full_to_read_is_no_answer(self):
        self.answer = [raw("2026-12-14T07:00:00Z", 60)]
        with patch.object(route, "MAX_ENTRIES", 1):
            self.assertEqual(self.ask()["data"]["code"], "unreachable")

    def test_no_key_asks_nothing(self):
        with patch.dict(os.environ, {"TOGGL_API_TOKEN": ""}):
            self.assertEqual(self.ask()["data"]["code"], "missing_credentials")
        self.assertEqual(self.requests, [])

    def test_bad_days(self):
        for body in ({}, {"from": "2026-12-20", "to": "2026-12-14"}, {"from": "2026-01-01", "to": "2026-12-14"},
                     {"from": "0001-01-01", "to": "0001-01-02"}, {"from": "9999-12-30", "to": "9999-12-31"}):
            with self.assertRaises(BadRequest):
                route.toggl_entries(body, self.config)


if __name__ == "__main__":
    unittest.main()
