"""`/__gittan/toggl-add` and `toggl-projects`: missing hours into Toggl, never twice."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path
from threading import Lock
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from core import bridge_toggl_add as route, bridge_toggl_entries as reading
from core.bridge_reported import BadRequest
from core.toggl_sync import existing_marker_tags

ITEM = {"project": "hotel-site", "togglProjectId": 8001, "start": "2026-12-16T10:00:00", "end": "2026-12-16T11:00:00", "seconds": 3600, "description": "Booking  form\n"}


class FakeToggl:
    def __init__(self):
        self.entries: list = []
        self.sent: list = []
        self.fail: dict = {}  # method -> (after how many, exception)

    def open(self, req, timeout=0):
        method, path = req.get_method(), req.full_url.split("toggl.com", 1)[1]
        self.sent.append((method, path))
        after, error = self.fail.get(method, (0, None))
        if error and sum(m == method for m, _ in self.sent) > after:
            raise error
        if method == "POST":
            entry = {**json.loads(req.data), "id": 9000 + len(self.sent)}
            self.entries.append(entry)
            return io.BytesIO(json.dumps(entry).encode())
        if method == "DELETE":
            self.entries = [e for e in self.entries if str(e["id"]) != path.rsplit("/", 1)[1]]
            return io.BytesIO(b"")
        if "/projects?" in path:
            return io.BytesIO(json.dumps([{"id": 8002, "name": "Web", "client_name": "Brewery"}, {"id": 8001, "name": "Hotel"}]).encode())
        return io.BytesIO(json.dumps(self.entries).encode())

    def count(self, method):
        return sum(m == method for m, _ in self.sent)


def http_error(code, **headers):
    msg = Message()
    for k, v in headers.items():
        msg[k.replace("_", "-")] = v
    return HTTPError("https://api.track.toggl.com", code, "", msg, io.BytesIO(b""))


class TogglAddTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / "timelog_projects.json"
        self.profiles = [{"name": "hotel-site", "match_terms": ["hotel"], "own_key": 1}, {"name": "other", "match_terms": ["x"]}]
        self.config.write_text(json.dumps({"projects": self.profiles}), encoding="utf-8")
        env = patch.dict(os.environ, {"TOGGL_API_TOKEN": "t", "TOGGL_WORKSPACE_ID": "7", "TZ": "UTC-2", "GITTAN_HOME": tmp.name})
        env.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(env.stop)
        reading.clear_toggl_cache()
        self.addCleanup(reading.clear_toggl_cache)
        self.toggl = FakeToggl()
        for patcher in (patch.object(route.toggl, "urlopen", self.toggl.open), patch.object(route, "PACE_SECONDS", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def add(self, *items):
        return route.handle_toggl_add({"action": "add", "items": list(items or [ITEM])}, self.config, Lock())

    def undo(self, op_id):
        return route.handle_toggl_add({"action": "undo", "opId": op_id}, self.config, Lock())

    def saved(self):
        return json.loads(self.config.read_text(encoding="utf-8"))["projects"]

    def test_added_at_the_hour_it_happened_and_read_back(self):
        out = self.add()
        self.assertEqual((out["ok"], out["data"]["added"], out["data"]["skipped"], out["data"]["stopped"]), (True, [0], [], None))
        [entry] = self.toggl.entries
        self.assertEqual(
            {k: entry[k] for k in ("start", "duration", "project_id", "workspace_id", "description", "tags")},
            {"start": "2026-12-16T10:00:00+02:00", "duration": 3600, "project_id": 8001, "workspace_id": 7, "description": "Booking form", "tags": ["gittan"]},
        )
        [read] = reading.toggl_entries({"from": "2026-12-14", "to": "2026-12-20"}, self.config)["data"]["entries"]
        self.assertEqual((read["start"], read["end"], read["fromGittan"], read["gittanProjects"]), ("2026-12-16T10:00:00", "2026-12-16T11:00:00", True, ["hotel-site"]))

    def test_the_project_link_is_saved_and_nothing_else_changes(self):
        self.add()
        self.assertEqual(self.saved(), [{**self.profiles[0], "toggl_project_id": 8001}, self.profiles[1]])

    def test_a_second_click_adds_nothing(self):
        self.add()
        out = self.add()
        self.assertEqual((out["data"]["added"], out["data"]["skipped"], out["data"]["opId"]), ([], [0], None))
        self.assertEqual(len(self.toggl.entries), 1)

    def test_work_timed_in_the_meantime_is_left_out(self):
        for start, duration, skipped in (
            ("2026-12-16T08:30:00Z", 3600, [0]),  # 10:30 to 11:30 on the person's clock
            ("2026-12-16T09:00:30Z", 3600, []),  # starts as the item ends
            ("2026-12-16T07:00:00Z", 3630, []),  # half a minute into it
        ):
            self.toggl.entries = [{"id": 1, "start": start, "duration": duration, "tags": None}]
            self.assertEqual(self.add()["data"]["skipped"], skipped, start)

    def test_a_days_sum_from_toggl_sync_covers_no_hour(self):
        self.toggl.entries = [{"id": 1, "start": "2026-12-16T08:00:00Z", "duration": 9000, "tags": ["gittan", "gittan:8001:2026-12-16"]}]
        self.assertEqual(self.add()["data"]["added"], [0])

    def test_reading_fails_so_nothing_is_written(self):
        self.toggl.fail["GET"] = (0, http_error(402, X_Toggl_Quota_Resets_In="1200"))
        self.assertEqual(self.add(), {"ok": False, "data": {"code": "quota", "retryAfterSeconds": 1200}})
        self.assertEqual(self.toggl.count("POST"), 0)

    def test_nothing_is_written_where_toggl_keeps_entries_back(self):
        refused = HTTPError("https://api.track.toggl.com", 400, "", Message(), io.BytesIO(b'"start_date must not be earlier than 2026-12-15"'))
        self.toggl.fail["GET"] = (0, refused)
        self.assertEqual(self.add(), {"ok": False, "data": {"code": "too_old", "availableFrom": "2026-12-17"}})
        self.assertEqual(self.toggl.count("POST"), 0)

    def test_quota_runs_out_midway(self):
        self.toggl.fail["POST"] = (1, http_error(402, X_Toggl_Quota_Resets_In="1200"))
        later = [{**ITEM, "start": f"2026-12-1{d}T10:00:00", "end": f"2026-12-1{d}T11:00:00"} for d in (7, 8)]
        out = self.add(ITEM, *later)["data"]
        self.assertEqual((out["added"], out["stopped"]), ([0], {"code": "quota", "retryAfterSeconds": 1200}))
        self.assertEqual(self.toggl.count("POST"), 2)
        self.assertTrue(self.undo(out["opId"])["ok"])
        self.assertEqual(self.toggl.entries, [])

    def test_failures_have_a_code_and_save_no_link(self):
        for error, code in ((http_error(403), "refused"), (http_error(401), "rejected"), (http_error(503), "unreachable"), (URLError("x"), "unreachable")):
            self.toggl.fail["POST"] = (0, error)
            self.assertEqual(self.add()["data"]["code"], code)
        self.assertEqual(self.saved(), self.profiles)

    def test_an_entry_that_cannot_be_logged_is_taken_back(self):
        with patch.object(route, "record_push", side_effect=OSError("disk full")):
            self.assertEqual(self.add()["data"]["code"], "log_failed")
        self.assertEqual(self.toggl.entries, [])

    def test_an_entry_neither_logged_nor_removed_is_not_called_undoable(self):
        self.toggl.fail["DELETE"] = (0, http_error(503))
        with patch.object(route, "record_push", side_effect=OSError("disk full")):
            out = self.add()["data"]
        self.assertEqual((out["added"], out["opId"], out["stopped"]), ([0], None, {"code": "not_undoable"}))

    def test_one_batch_never_covers_the_same_hour_twice(self):
        half_past = {**ITEM, "start": "2026-12-16T10:30:00", "end": "2026-12-16T11:30:00"}
        after = {**ITEM, "start": "2026-12-16T11:00:00", "end": "2026-12-16T12:00:00"}
        out = self.add(ITEM, ITEM, half_past, after)["data"]
        self.assertEqual((out["added"], out["skipped"]), ([0, 3], [1, 2]))

    def test_a_row_starting_as_a_short_one_ends_is_its_own(self):
        short = {**ITEM, "end": "2026-12-16T10:01:00", "seconds": 60}
        after = {**ITEM, "start": "2026-12-16T10:01:00", "end": "2026-12-16T11:01:00"}
        self.assertEqual(self.add(short, after)["data"]["added"], [0, 1])
        self.assertEqual(self.add(short, after)["data"]["skipped"], [0, 1])

    def test_a_minute_inside_a_timer_is_covered(self):
        self.toggl.entries = [{"id": 1, "start": "2026-12-16T08:00:00Z", "duration": 60, "tags": None}]
        self.assertEqual(self.add({**ITEM, "end": "2026-12-16T10:01:00", "seconds": 60})["data"]["skipped"], [0])

    def test_the_length_written_must_be_free_too(self):
        self.toggl.entries = [{"id": 1, "start": "2026-12-16T08:05:00Z", "duration": 3600, "tags": None}]
        out = self.add({**ITEM, "end": "2026-12-16T10:01:00", "seconds": 900})["data"]
        self.assertEqual(out["skipped"], [0])

    def test_undo_answers_when_the_log_cannot_be_updated(self):
        op_id = self.add()["data"]["opId"]
        with patch("core.toggl_oplog.mark_rolled_back", side_effect=OSError("disk full")):
            self.assertEqual(self.undo(op_id)["data"], {"code": "ok", "removed": 1})
        self.assertEqual(reading.toggl_entries({"from": "2026-12-14", "to": "2026-12-20"}, self.config)["data"]["entries"], [])

    def test_undo_removes_only_what_was_added_and_can_be_retried(self):
        mine = {"id": 1, "start": "2026-12-16T06:00:00Z", "duration": 3600, "tags": None}
        self.toggl.entries = [mine]
        op_id = self.add()["data"]["opId"]
        self.toggl.fail["DELETE"] = (0, http_error(503))
        self.assertEqual(self.undo(op_id)["data"], {"code": "unreachable", "httpStatus": 503, "left": 1})
        self.toggl.fail.clear()
        self.assertEqual(self.undo(op_id)["data"], {"code": "ok", "removed": 1})
        self.assertEqual(self.toggl.entries, [mine])
        with self.assertRaises(BadRequest):
            self.undo("someone-elses")

    def test_toggl_sync_does_not_post_the_day_on_top(self):
        self.add()
        creds = route.toggl.resolve_toggl_credentials(object())
        self.assertIn("gittan:8001:2026-12-16", existing_marker_tags(creds, "2026-12-16", "2026-12-17"))

    def test_a_days_sum_marks_only_the_day_it_names(self):
        self.toggl.entries = [{"id": 1, "start": "2026-12-15T22:15:00Z", "duration": 900, "project_id": 8001, "tags": ["gittan", "gittan:8001:2026-12-15"]}]
        creds = route.toggl.resolve_toggl_credentials(object())
        self.assertEqual(existing_marker_tags(creds, "2026-12-15", "2026-12-17"), {"gittan:8001:2026-12-15"})

    def test_toggl_sync_counts_days_as_the_report_does_across_a_clock_change(self):
        with patch.dict(os.environ, {"TZ": "CET-1CEST,M3.5.0,M10.5.0/3"}):
            time.tzset()
            offset = time.localtime().tm_isdst
            other_half = "2026-01-15" if offset else "2026-07-01"
            late = "00:15:00" if offset else "23:30:00"
            self.add({**ITEM, "start": f"{other_half}T{late}", "end": f"{other_half}T{late}", "seconds": 900})
            creds = route.toggl.resolve_toggl_credentials(object())
            self.assertEqual(existing_marker_tags(creds, other_half, other_half), {f"gittan:8001:{other_half}"})
        time.tzset()

    def test_projects_and_their_links(self):
        self.add()
        data = route.toggl_projects(self.config)["data"]
        self.assertEqual(data["projects"], [{"id": 8001, "name": "Hotel", "client": ""}, {"id": 8002, "name": "Web", "client": "Brewery"}])
        self.assertEqual(data["linked"], {"hotel-site": 8001})

    def test_missing_keys_ask_nothing(self):
        for unset, code in (("TOGGL_API_TOKEN", "missing_credentials"), ("TOGGL_WORKSPACE_ID", "missing_workspace")):
            with patch.dict(os.environ, {unset: ""}):
                self.assertEqual(self.add()["data"]["code"], code)
                self.assertEqual(route.toggl_projects(self.config)["data"]["code"], code)
        self.assertEqual(self.toggl.sent, [])

    def test_bad_items(self):
        for bad in ({"start": "yesterday"}, {"start": "2026-12-16T10:00:00Z"}, {"end": "2026-12-16T09:00:00"}, {"seconds": 0}, {"seconds": True},
                    {"togglProjectId": "8001"}, {"description": None}, {"end": "2026-12-19T09:00:00"}):
            with self.subTest(bad), self.assertRaises(BadRequest):
                self.add({**ITEM, **bad})
        with self.assertRaises(BadRequest):
            route.handle_toggl_add({"action": "add", "items": []}, self.config, Lock())


if __name__ == "__main__":
    unittest.main()
