"""`gittan serve`: request contracts, guards, billing, and a real round trip on synthetic data."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.local_bridge import (
    _REPORT_CACHE,
    _REPORT_CACHE_MAX,
    BadRequest,
    BridgeConfig,
    build_billing,
    clear_report_cache,
    cors_origin,
    customers_args,
    host_allowed,
    make_server,
    normalise_origin,
    origin_allowed,
    projects_args,
    report_args,
    run_gittan,
)

# The fictional customers the /demo/friday screens already use.
KETTU = "display_name: Kettu Logistics Oy\nbilling_model: hourly\nhourly_rate_eur: 95\ngittan_customer_keys:\n  - Kettu Logistics Oy\n"
SAIMAA = "display_name: Saimaa Studio Oy\nhourly_rate_eur: 85\ngittan_customer_keys:\n  - Saimaa Studio Oy\n"
PROJECTS = {
    "projects": [
        {"name": "kettu-portal", "customer": "Kettu Logistics Oy", "match_terms": ["kettu"]},
        {"name": "saimaa-site", "customer": "Saimaa Studio Oy", "match_terms": ["saimaa"]},
        {"name": "internal", "match_terms": ["gittan"]},
    ]
}


def _home(tmp: str) -> Path:
    home = Path(tmp)
    folder = home / "invoice" / "customers"
    folder.mkdir(parents=True)
    (folder / "kettu.yaml").write_text(KETTU, encoding="utf-8")
    (folder / "saimaa.yaml").write_text(SAIMAA, encoding="utf-8")
    (home / "timelog_projects.json").write_text(json.dumps(PROJECTS), encoding="utf-8")
    return home


class ArgsTests(unittest.TestCase):
    def test_projects_contract(self):
        self.assertEqual(projects_args({"action": "show"}), ["projects-show", "--json"])
        self.assertEqual(
            projects_args({"action": "set", "project": "kettu-portal", "addTerms": ["kettu.fi"], "nocfoContactId": None, "dryRun": True}),
            ["projects-set", "--json", "--add-term", "kettu.fi", "--nocfo-contact-id", "none", "--dry-run", "--", "kettu-portal"],
        )
        for bad in (
            {"action": "delete"},
            {"action": "set", "project": "p"},
            {"action": "set", "project": "--help", "addTerms": ["x"]},
            {"action": "set", "project": "p", "addTerms": ["-rf"]},
            {"action": "set", "project": "p", "nocfoContactId": True},
            {"action": "set", "project": "p", "nocfoContactId": -3},
        ):
            with self.assertRaises(BadRequest, msg=bad):
                projects_args(bad)

    def test_customers_contract(self):
        self.assertEqual(
            customers_args({"action": "set", "slug": "kettu", "hourlyRate": 99.5, "addKeys": ["Kettu  Oy"], "create": False}),
            ["customers-set", "--json", "--hourly-rate", "99.50", "--add-key", "Kettu  Oy", "--", "kettu"],
        )
        self.assertIn("19.99", customers_args({"action": "set", "slug": "k", "hourlyRate": 19.99}))
        self.assertEqual(
            customers_args({"action": "set", "slug": "new-co", "name": "New  Co", "hourlyRate": 90, "create": True}),
            ["customers-set", "--json", "--name", "New Co", "--hourly-rate", "90", "--create", "--", "new-co"],
        )
        for bad in (
            {"action": "set", "slug": "../etc", "name": "x"},
            {"action": "set", "slug": "k", "hourlyRate": 1.234},
            {"action": "set", "slug": "k", "hourlyRate": True},
            {"action": "set", "slug": "k", "name": 'Quote "Oy"'},
            {"action": "set", "slug": "k", "create": True, "hourlyRate": 5},
            {"action": "set", "slug": "k"},
        ):
            with self.assertRaises(BadRequest, msg=bad):
                customers_args(bad)

    def test_report_contract(self):
        args = report_args({"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(args[:5], ["report", "--from", "2026-12-01", "--to", "2026-12-06"])
        self.assertIn("--format", args)
        self.assertIn("json", args)
        default = report_args({})
        self.assertEqual(default[0], "report")
        self.assertRegex(default[2], r"\d{4}-\d{2}-\d{2}")
        self.assertLessEqual(default[2], default[4])
        for bad in (
            {"from": "yesterday"},
            {"from": "2026-12-06", "to": "2026-12-01"},
            {"to": 1},
            {"from": "2026-02-30", "to": "2026-03-01"},
        ):
            with self.assertRaises(BadRequest, msg=bad):
                report_args(bad)


class GuardTests(unittest.TestCase):
    def test_origins(self):
        allowed = frozenset({"https://hive.example"})
        self.assertTrue(origin_allowed(None, allowed))
        self.assertTrue(origin_allowed("http://localhost:8080", allowed))
        self.assertTrue(origin_allowed("http://127.0.0.1:5173", allowed))
        self.assertTrue(origin_allowed("https://hive.example", allowed))
        self.assertFalse(origin_allowed("https://evil.example", allowed))
        self.assertFalse(origin_allowed("http://localhost.evil.example", allowed))
        self.assertFalse(origin_allowed("null", allowed))

    def test_cors_echo_is_strict(self):
        allowed = frozenset({"https://hive.example"})
        self.assertEqual(cors_origin("https://hive.example", allowed), "https://hive.example")
        self.assertEqual(cors_origin("http://localhost:8080", allowed), "http://localhost:8080")
        self.assertIsNone(cors_origin("https://evil.example", allowed))
        self.assertIsNone(cors_origin("http://localhost:8080\r\nSet-Cookie: x=1", allowed))
        self.assertIsNone(cors_origin(None, allowed))
        self.assertEqual(cors_origin("http://127.0.0.2:5173", allowed), "http://127.0.0.2:5173")
        self.assertIsNone(cors_origin("http://128.0.0.1:5173", allowed))
        v6 = frozenset({normalise_origin("https://[2001:db8::10]")})
        self.assertEqual(cors_origin("https://[2001:db8::10]", v6), "https://[2001:db8::10]")

    def test_host_header_blocks_rebinding(self):
        self.assertTrue(host_allowed("127.0.0.1:8787", 8787))
        self.assertTrue(host_allowed("localhost:8787", 8787))
        self.assertFalse(host_allowed("evil.example:8787", 8787))
        self.assertFalse(host_allowed("127.0.0.1:9999", 8787))
        self.assertFalse(host_allowed(None, 8787))

    def test_normalise_origin(self):
        self.assertEqual(normalise_origin("https://Hive.Example/"), "https://hive.example")
        with self.assertRaises(ValueError):
            normalise_origin("https://hive.example/app")


class BillingTests(unittest.TestCase):
    def test_same_shape_as_billing_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = _home(tmp)
            billing = build_billing(home / "timelog_projects.json", home)
        self.assertEqual(billing["schema_version"], "1")
        self.assertEqual([(c["slug"], c["hourly_rate_eur"]) for c in billing["customers"]], [("kettu", 95.0), ("saimaa", 85.0)])
        self.assertEqual(billing["projectToCustomer"], {"kettu-portal": "Kettu Logistics Oy", "saimaa-site": "Saimaa Studio Oy"})
        self.assertEqual(billing["problems"], [])


class ServerTests(unittest.TestCase):
    """A real server on a free port; the CLI runs for real against a synthetic GITTAN_HOME."""

    def setUp(self):
        _REPORT_CACHE.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = _home(self.tmp.name)
        self.env = patch.dict(os.environ, {"GITTAN_HOME": str(self.home)})
        self.env.start()
        self.config = BridgeConfig(
            port=0,
            projects_config=self.home / "timelog_projects.json",
            allowed_origins=frozenset({"https://hive.example"}),
            runner=run_gittan,
        )
        self.server = make_server(self.config)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.tmp.cleanup()

    def request(self, method, route, body=None, origin=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.config.port, timeout=60)
        headers = {"Host": host or f"127.0.0.1:{self.config.port}"}
        if origin:
            headers["Origin"] = origin
        raw = None
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, f"/__gittan/{route}", body=raw, headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, dict(res.getheaders()), (json.loads(data) if data else None)

    def test_health_and_billing(self):
        status, headers, body = self.request("POST", "health", {}, origin="https://hive.example")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "https://hive.example")
        status, _, body = self.request("POST", "billing", {})
        self.assertEqual(len(body["data"]["customers"]), 2)

    def test_refuses_foreign_origin_and_rebinding(self):
        status, headers, _ = self.request("POST", "billing", {}, origin="https://evil.example")
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        status, _, _ = self.request("POST", "billing", {}, host=f"evil.example:{self.config.port}")
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "billing")
        self.assertEqual(status, 405)

    def test_preflight_allows_private_network(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.config.port, timeout=10)
        conn.request("OPTIONS", "/__gittan/customers", headers={
            "Host": f"127.0.0.1:{self.config.port}",
            "Origin": "https://hive.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Private-Network": "true",
        })
        res = conn.getresponse()
        res.read()
        conn.close()
        self.assertEqual(res.status, 204)
        self.assertEqual(res.getheader("Access-Control-Allow-Private-Network"), "true")

    def test_edit_a_rate_through_the_bridge(self):
        status, _, body = self.request("POST", "customers", {"action": "set", "slug": "kettu", "hourlyRate": 99}, origin="http://localhost:8080")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body)
        self.assertIn("hourly_rate_eur: 99", (self.home / "invoice" / "customers" / "kettu.yaml").read_text())
        _, _, body = self.request("POST", "customers", {"action": "show"})
        self.assertEqual({c["slug"]: c["hourly_rate_eur"] for c in body["data"]["customers"]}, {"kettu": 99.0, "saimaa": 85.0})

    def test_summarize_says_when_no_ai_is_configured(self):
        with patch.dict(os.environ, {"GITTAN_SUMMARIZE_CMD": ""}):
            status, _, body = self.request("POST", "summarize", {"rows": [{"date": "2026-11-23", "project": "p", "hours": 1}]})
        self.assertEqual(status, 200)
        self.assertEqual((body["ok"], body["configured"]), (False, False))

    def test_children_use_the_bridge_projects_config(self):
        calls = []
        self.config.runner = lambda args: calls.append(args) or (True, "{}")
        self.request("POST", "projects", {"action": "show"})
        self.request("POST", "customers", {"action": "show"})
        path = str(self.home / "timelog_projects.json")
        self.assertEqual(calls[0][:3], ["projects-show", "--config", path])
        self.assertEqual(calls[1][:3], ["customers-show", "--projects-config", path])

    def test_report_uses_the_bridge_projects_config(self):
        calls = []
        self.config.runner = lambda args: calls.append(args) or (True, '{"version": "4"}')
        status, _, body = self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["data"]["version"], "4")
        path = str(self.home / "timelog_projects.json")
        self.assertEqual(calls[0][:3], ["report", "--projects-config", path])
        self.assertIn("--screen-time", calls[0])
        self.assertNotIn("--shadow-replay", calls[0])  # same hours as `gittan report` in the terminal
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(len(calls), 1)

    def test_report_cache_drops_expired_entries_and_stays_small(self):
        import time

        stale = ("report", "--projects-config", "old")
        _REPORT_CACHE[stale] = (time.monotonic() - 60, "{}")
        calls = []
        self.config.runner = lambda args: calls.append(args) or (True, '{"version": "4"}')
        for day in range(1, 6):
            self.request("POST", "report", {"from": f"2026-11-{day:02d}", "to": f"2026-11-{day:02d}"})
        self.assertNotIn(stale, _REPORT_CACHE)
        self.assertLessEqual(len(_REPORT_CACHE), _REPORT_CACHE_MAX)
        self.assertEqual(len(calls), 5)

    def test_an_older_report_answers_at_once_and_refreshes_in_the_background(self):
        import time

        release = threading.Event()
        calls = []

        def runner(args):
            calls.append(1)
            if len(calls) > 1:
                release.wait(5)  # the refresh is slow
            return True, '{"version": "%d"}' % len(calls)

        self.config.runner = runner
        body = {"from": "2026-12-01", "to": "2026-12-06"}
        self.assertEqual(self.request("POST", "report", body)[2]["data"]["version"], "1")
        key = next(iter(_REPORT_CACHE))
        _REPORT_CACHE[key] = (time.monotonic() - 120, _REPORT_CACHE[key][1])  # two minutes old
        started = time.monotonic()
        status, _, answer = self.request("POST", "report", body)
        self.assertEqual(status, 200)
        self.assertEqual(answer["data"]["version"], "1")  # the older one, without waiting
        self.assertLess(time.monotonic() - started, 2)
        release.set()
        deadline = time.monotonic() + 5
        while _REPORT_CACHE[key][1] != '{"version": "2"}' and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.request("POST", "report", body)[2]["data"]["version"], "2")
        self.assertEqual(len(calls), 2)

    def test_a_page_that_hangs_up_leaves_no_traceback(self):
        import io
        import socket
        from contextlib import redirect_stderr

        release = threading.Event()
        answered = threading.Event()
        finished = threading.Event()

        def runner(args):
            release.wait(5)
            answered.set()  # the handler goes on to write the answer to a closed socket
            return True, '{"version": "4"}'

        original = self.server.shutdown_request

        def shutdown_request(request):
            original(request)
            finished.set()  # the request is fully handled (after any error report)

        self.server.shutdown_request = shutdown_request
        self.config.runner = runner
        raw = json.dumps({"from": "2026-12-01", "to": "2026-12-06"}).encode()
        err = io.StringIO()
        with redirect_stderr(err):
            sock = socket.create_connection(("127.0.0.1", self.config.port))
            sock.sendall(
                f"POST /__gittan/report HTTP/1.1\r\nHost: 127.0.0.1:{self.config.port}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n".encode() + raw
            )
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
            sock.close()  # the browser reloads: connection reset
            release.set()
            self.assertTrue(finished.wait(10), "the server never finished the request")
        self.assertTrue(answered.is_set())
        self.assertNotIn("Traceback", err.getvalue())

    def test_last_report_is_shown_at_once_after_a_restart(self):
        release = threading.Event()
        calls = []

        def runner(args):
            calls.append(1)
            if len(calls) > 1:
                release.wait(5)  # the rebuild after the restart is slow
            return True, '{"version": "%d"}' % len(calls)

        self.config.runner = runner
        first = self.request("POST", "report", {})[2]
        self.assertEqual(first["data"]["version"], "1")
        self.assertFalse(first["refreshing"])
        saved = list((self.home / "cache" / "serve").glob("report-default-*.json"))
        self.assertEqual(len(saved), 1)
        cache_file = saved[0]
        self.assertEqual(cache_file.stat().st_mode & 0o777, 0o600)

        _REPORT_CACHE.clear()  # gittan serve restarted: memory is gone, the file is not
        started = time.monotonic()
        again = self.request("POST", "report", {})[2]
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(again["data"]["version"], "1")
        self.assertTrue(again["refreshing"])  # the page asks again for the new one
        release.set()
        deadline = time.monotonic() + 5
        while json.loads(cache_file.read_text())["output"] != '{"version": "2"}' and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.request("POST", "report", {})[2]["data"]["version"], "2")

    def test_a_failed_refresh_is_told_once_with_the_older_hours(self):
        calls = []

        def runner(args):
            calls.append(1)
            if len(calls) == 1:
                return True, '{"version": "1"}'
            return False, "collector exploded"

        self.config.runner = runner
        self.request("POST", "report", {})
        _REPORT_CACHE.clear()  # restart: the next answer comes from disk and starts a rebuild
        self.assertTrue(self.request("POST", "report", {})[2]["refreshing"])
        deadline = time.monotonic() + 5
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.1)
        told = self.request("POST", "report", {})[2]
        self.assertEqual(told["data"]["version"], "1")
        self.assertFalse(told["refreshing"])
        self.assertIn("collector exploded", told["refreshError"])
        again = self.request("POST", "report", {})[2]
        self.assertEqual(again["refreshError"], "")  # told once; this ask tries again
        self.assertTrue(again["refreshing"])

    def test_another_projects_config_never_shows_the_saved_hours(self):
        from core import bridge_report_cache as cache

        args_a = ["report", "--projects-config", "/a.json", "--from", "2026-09-01", "--to", "2026-12-01"]
        args_b = ["report", "--projects-config", "/b.json", "--from", "2026-09-01", "--to", "2026-12-01"]
        moved = ["report", "--projects-config", "/a.json", "--from", "2026-09-02", "--to", "2026-12-02"]
        name = cache.disk_name_for(tuple(args_a), True)
        self.assertEqual(name, cache.disk_name_for(tuple(moved), True))  # a new day still finds it
        self.assertNotEqual(name, cache.disk_name_for(tuple(args_b), True))

    def test_report_files_on_disk_stay_few_and_recent(self):
        from core import bridge_report_cache as cache

        folder = cache.cache_dir(self.home)
        folder.mkdir(parents=True, exist_ok=True)
        expired = folder / "report-expired.json"
        expired.write_text("{}")
        old = time.time() - cache.DISK_MAX_SECONDS - 60
        os.utime(expired, (old, old))
        for day in range(1, cache.DISK_MAX_FILES + 4):
            cache._write_disk(self.home, f"report-{day:02d}", "{}")
            os.utime(folder / f"report-{day:02d}.json", (time.time() - 100 + day, time.time() - 100 + day))
        cache._write_disk(self.home, "report-last", "{}")
        left = sorted(p.name for p in folder.glob("report-*.json"))
        self.assertNotIn("report-expired.json", left)
        self.assertIn("report-last.json", left)
        self.assertLessEqual(len(left), cache.DISK_MAX_FILES)

    def test_a_saved_project_rule_also_drops_the_report_on_disk(self):
        self.config.runner = lambda args: (True, '{"version": "4"}')
        self.request("POST", "report", {})
        cache_dir = self.home / "cache" / "serve"
        self.assertTrue(any(cache_dir.glob("report-*.json")))
        clear_report_cache(self.config)
        self.assertFalse(any(cache_dir.glob("report-*.json")))

    def test_report_does_not_hold_the_edit_lock(self):
        seen = []

        def runner(args):
            seen.append(self.config.lock.acquire(blocking=False))
            if seen[-1]:
                self.config.lock.release()
            return True, '{"version": "4"}'

        self.config.runner = runner
        status, _, body = self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(seen, [True])

    def test_reports_do_not_capture_evidence_at_the_same_time(self):
        arrived = []
        release = threading.Event()

        def runner(args):
            arrived.append(1)
            if len(arrived) == 1:
                release.wait(2)
            return True, '{"version": "4"}'

        self.config.runner = runner
        threads = [
            threading.Thread(
                target=self.request,
                args=("POST", "report", {"from": f"2026-10-0{day}", "to": f"2026-10-0{day}"}),
            )
            for day in (1, 2)
        ]
        for thread in threads:
            thread.start()
        try:
            deadline = time.monotonic() + 1
            while len(arrived) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
            self.assertEqual(len(arrived), 1)
        finally:
            release.set()
        for thread in threads:
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(arrived), 2)

    def test_a_save_during_a_report_is_not_cached(self):
        calls = []

        def runner(args):
            calls.append(args[0])
            if args[0] == "report":
                clear_report_cache()
            return True, '{"version": "4"}'

        self.config.runner = runner
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(_REPORT_CACHE, {})
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(calls.count("report"), 2)

    def test_saved_project_rule_drops_the_cached_report(self):
        calls = []

        def runner(args):
            calls.append(args[0])
            return True, '{"version": "4"}'

        self.config.runner = runner
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.request(
            "POST",
            "projects",
            {"action": "set", "project": "kettu-portal", "addTerms": ["kettu.example"], "dryRun": True},
        )
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(calls.count("report"), 1)
        self.request(
            "POST",
            "projects",
            {"action": "set", "project": "kettu-portal", "addTerms": ["kettu.example"]},
        )
        self.request("POST", "report", {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(calls.count("report"), 2)

    def test_report_rejects_a_bad_date_without_running(self):
        calls = []
        self.config.runner = lambda args: calls.append(args) or (True, "{}")
        for body in (
            {"from": "yesterday", "to": "2026-12-06"},
            {"from": "2026-02-30", "to": "2026-03-01"},
        ):
            status, _, _ = self.request("POST", "report", body)
            self.assertEqual(status, 400, body)
        self.assertEqual(calls, [])

    def test_report_returns_sessions_from_the_worklog(self):
        day = "2026-12-06"
        (self.home / "TIMELOG.md").write_text(
            f"# TIMELOG\n\n## {day} 09:15\n- kettu: drafted the intake form\n\n"
            f"## {day} 13:40\n- kettu: reviewed the intake form\n",
            encoding="utf-8",
        )
        config = json.loads((self.home / "timelog_projects.json").read_text(encoding="utf-8"))
        config["worklog"] = "TIMELOG.md"
        (self.home / "timelog_projects.json").write_text(json.dumps(config), encoding="utf-8")
        status, _, body = self.request("POST", "report", {"from": day, "to": day})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body.get("output"))
        sessions = [
            session
            for bucket in (body["data"].get("days") or {}).values()
            for session in (bucket.get("sessions") or [])
        ]
        self.assertGreaterEqual(len(sessions), 1)
        self.assertIn("kettu-portal", sessions[0].get("projects") or [])

    def test_bad_request_runs_nothing(self):
        calls = []
        self.config.runner = lambda args: calls.append(args) or (True, "{}")
        status, _, _ = self.request("POST", "customers", {"action": "set", "slug": "../x", "name": "x"})
        self.assertEqual(status, 400)
        self.assertEqual(calls, [])

    def test_starting_looks_up_no_name(self):
        with patch("socket.getfqdn", side_effect=AssertionError("name lookup")):
            server = make_server(BridgeConfig(port=0, projects_config=self.config.projects_config))
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_name, "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
