"""`/__gittan/toggl-entries`: the person's own Toggl entries, read-only."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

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

    def test_no_key_asks_nothing(self):
        with patch.dict(os.environ, {"TOGGL_API_TOKEN": ""}):
            self.assertEqual(self.ask()["data"]["code"], "missing_credentials")
        self.assertEqual(self.requests, [])

    def test_bad_days(self):
        for body in ({}, {"from": "2026-12-20", "to": "2026-12-14"}, {"from": "2026-01-01", "to": "2026-12-14"}):
            with self.assertRaises(BadRequest):
                route.toggl_entries(body, self.config)


if __name__ == "__main__":
    unittest.main()
