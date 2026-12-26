"""Local HTTP bridge for the Gittan web view (`gittan serve`).

The web view (gittan-hive) can be opened from anywhere, but the data it edits
stays on this machine: hours, project rules, customers and keys never leave it.
This bridge listens on 127.0.0.1 only and answers the same ``/__gittan/*``
requests the web view's dev server used to answer, by running the same
prompt-free ``gittan`` commands (``projects-show/-set``, ``customers-show/-set``).
``/__gittan/report`` returns ``gittan report`` as JSON for the week view.
``/__gittan/reported`` reads and persists confirmed hours in the same store as
``gittan reported review``. ``/__gittan/nocfo-invoice`` previews and creates
NoCFO sales-invoice DRAFTS (never accepts or sends) from confirmed hours.
``GET /__gittan/nocfo-invoice/status`` reads live NoCFO invoice status for
recorded or requested draft IDs (strictly read-only).
``/__gittan/intent`` lists unattributed chat sessions and binds one to a
project, in the same log as ``gittan intent`` (``core/bridge_intent.py``).
``/__gittan/block-edits`` keeps corrected clock times and invoice text for one
block (``core/bridge_block_edits.py``). ``/__gittan/invoiced`` keeps which hours were
invoiced and makes the work report PDF (``core/bridge_invoiced.py``). ``/__gittan/backup``
hands over a zip of the data folder without keys (``core/data_backup.py``).
``/__gittan/git-install`` opens Apple's own dialog for installing git.
``/__gittan/project-totals`` sums confirmed and detected-max hours per project
from files on disk (``core/project_totals.py``). ``/__gittan/summarize`` runs
the person's own configured AI command (``core/summarize.py``).
``/__gittan/unmapped`` lists URL hosts and new repos no project claims (``gittan review --json``) and links them to a project
(``gittan review-apply``, ``core/bridge_unmapped.py``). ``/__gittan/onboard``
is the web view's first-run guide: what is set up, and the first customer +
project (``gittan onboard``, ``core/bridge_onboard.py``).
``GET /__gittan/doctor`` returns ``gittan doctor --json`` for the health card
(``core/bridge_doctor.py``). ``GET /__gittan/health`` answers in a browser, and
every other GET path is the web view, when one is installed
(``core/serve_ui.py``), or a short status page.

Guards, in order: a loopback socket, a loopback Host header, an Origin that is
loopback or passed with ``--allow-origin``, POST with a JSON body, and argv
with no shell. A value starting with ``-`` is refused.
"""

from __future__ import annotations

import base64
import json
import math
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from socketserver import TCPServer
from typing import Callable, Optional
from urllib.parse import urlsplit

from core import bridge_report_cache as report_cache
from core.bridge_intent import (
    default_collector as default_intent_collector,
    intent_set,
    intent_show,
)
from core.bridge_nocfo import parse_nocfo_request, run_nocfo_invoice
from core.bridge_nocfo_status import parse_nocfo_status_query, run_nocfo_invoice_status
from core.bridge_reported import BadRequest, reported_set, reported_show
from core.bridge_sync import discover_sync_sources, resolve_calendar_names
from core.bridge_unmapped import clear_cache as clear_unmapped_cache, handle_unmapped
from core.config import gittan_data_dir, load_projects_config_payload
from core.customer_files import billing_layer

ROUTE_PREFIX = "/__gittan/"
# Read-only routes answered on GET (see handle_get).
GET_ROUTES = frozenset({"health", "nocfo-invoice/status", "doctor", "sync-sources"})
MAX_BODY = 200_000  # a week of rows for /summarize; edits are far smaller
MAX_ITEMS = 50
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


# --- request parsing: the same contracts as briox-buddy's dev bridges ---------


def _text(value: object, *, quotes_ok: bool = True, exact: bool = False) -> str:
    """One value. ``exact`` keeps inner spaces (customer keys must match a project value)."""
    if not isinstance(value, str) or re.search(r"[\0\r\n\t]", value):
        raise BadRequest("text value expected")
    if not quotes_ok and re.search(r"[\"\\]", value):
        raise BadRequest("quotes and backslashes are not allowed here")
    text = value.strip() if exact else " ".join(value.split())
    if not text or len(text) > 200 or text.startswith("-"):
        raise BadRequest("text must be 1-200 characters and not start with '-'")
    return text


def _texts(value: object, *, quotes_ok: bool = True, exact: bool = False) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise BadRequest(f"a list of at most {MAX_ITEMS} values expected")
    return [_text(v, quotes_ok=quotes_ok, exact=exact) for v in value]


def _id_arg(body: dict, key: str, flag: str) -> list[str]:
    if key not in body:
        return []
    value = body[key]
    if value is None:
        return [flag, "none"]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**53:
        raise BadRequest(f"{key} must be a positive whole number or null")
    return [flag, str(value)]


def projects_args(body: dict) -> list[str]:
    action = body.get("action")
    if action == "show":
        return ["projects-show", "--json"]
    if action != "set":
        raise BadRequest("action must be show or set")
    project = _text(body.get("project"))
    add, remove = _texts(body.get("addTerms")), _texts(body.get("removeTerms"))
    ids = _id_arg(body, "nocfoContactId", "--nocfo-contact-id") + _id_arg(body, "nocfoProductId", "--nocfo-product-id")
    if not add and not remove and not ids:
        raise BadRequest("nothing to change")
    return [
        "projects-set",
        "--json",
        *[a for t in add for a in ("--add-term", t)],
        *[a for t in remove for a in ("--remove-term", t)],
        *ids,
        *(["--dry-run"] if body.get("dryRun") is True else []),
        "--",
        project,
    ]


def customers_args(body: dict) -> list[str]:
    action = body.get("action")
    if action == "show":
        return ["customers-show", "--json"]
    if action != "set":
        raise BadRequest("action must be show or set")
    slug = body.get("slug")
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise BadRequest("slug must be lower-case letters, digits and '-'")
    name = _text(body["name"], quotes_ok=False) if "name" in body else None
    add = _texts(body.get("addKeys"), quotes_ok=False, exact=True)
    remove = _texts(body.get("removeKeys"), quotes_ok=False, exact=True)
    rate_args: list[str] = []
    if "hourlyRate" in body:
        rate = body["hourlyRate"]
        if rate is None:
            rate_args = ["--hourly-rate", "none"]
        elif (
            isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate)
            and 0 < rate < 100_000 and round(rate, 2) == rate
        ):
            rate_args = ["--hourly-rate", f"{rate:g}" if float(rate).is_integer() else f"{rate:.2f}"]
        else:
            raise BadRequest("hourlyRate must be a number above 0 with at most 2 decimals, or null")
    create = body.get("create") is True
    if create and not name:
        raise BadRequest("a new customer needs a name")
    if name is None and not rate_args and not add and not remove:
        raise BadRequest("nothing to change")
    return [
        "customers-set",
        "--json",
        *(["--name", name] if name is not None else []),
        *rate_args,
        *[a for k in add for a in ("--add-key", k)],
        *[a for k in remove for a in ("--remove-key", k)],
        *(["--create"] if create else []),
        *(["--dry-run"] if body.get("dryRun") is True else []),
        "--",
        slug,
    ]


def report_args(body: dict, *, calendar_names: str = "") -> list[str]:
    """``gittan report`` for the week view. Defaults to the last 90 days, same as the export."""
    from datetime import date, timedelta

    if "refresh" in body and not isinstance(body["refresh"], bool):
        raise BadRequest("refresh must be a boolean")
    start = body.get("from")
    end = body.get("to")
    if start is None and end is None:
        today = date.today()
        start, end = (today - timedelta(days=90)).isoformat(), today.isoformat()
    for label, value in (("from", start), ("to", end)):
        if not isinstance(value, str) or not DAY.fullmatch(value):
            raise BadRequest(f"{label} must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise BadRequest(f"{label} must be YYYY-MM-DD") from None
    if start > end:
        raise BadRequest("from must be on or before to")
    # The same hours as `gittan report` in the terminal: no --shadow-replay on, which
    # adds stored evidence (cloud-agent commits) that the CLI leaves out by default.
    args = ["report", "--from", start, "--to", end, "--screen-time", "off", "--format", "json", "--quiet", "--stored-days", "on"]
    if calendar_names:
        args.extend(["--calendar-source", "on", "--calendar-names", calendar_names])
    return args


def build_billing(projects_config: Path, data_dir: Optional[Path] = None) -> dict:
    try:
        payload, problem = load_projects_config_payload(projects_config), None
    except (OSError, ValueError) as exc:
        payload, problem = {"projects": []}, f"{projects_config.name}: {exc}"
    layer = billing_layer(payload, data_dir)
    if problem:
        layer["problems"].append(problem)
    return layer


# --- policy --------------------------------------------------------------------


def _is_loopback_host(host: str) -> bool:
    host = host.strip("[]")
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def origin_allowed(origin: Optional[str], allowed: frozenset[str]) -> bool:
    """No Origin (curl, scripts on this machine), a loopback page, or an origin the operator allowed."""
    if origin is None:
        return True
    if origin in allowed:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and bool(parts.hostname) and _is_loopback_host(parts.hostname or "")


def credential_origin_allowed(origin: Optional[str], allowed: frozenset[str], port: int) -> bool:
    """Who may save or clear stored credentials: stricter than ``origin_allowed``.

    Only the page gittan serve itself serves (any loopback spelling on this port),
    an origin the operator allowed explicitly, or no Origin (a process on this
    machine, which could write the file anyway). Other loopback pages, such as a
    dev server on another port, are refused.
    """
    if origin is None or origin in allowed:
        return True
    parts = urlsplit(origin)
    if parts.scheme != "http" or not parts.hostname or not _is_loopback_host(parts.hostname):
        return False
    try:
        return parts.port == port
    except ValueError:
        return False


_ORIGIN_SHAPE = re.compile(r"https?://[A-Za-z0-9.-]+(?::\d{1,5})?|https?://\[::1\](?::\d{1,5})?")


_LOOPBACK_HOSTS = {"localhost": "localhost", "127.0.0.1": "127.0.0.1", "::1": "[::1]"}


def _loopback_header_host(hostname: str) -> Optional[str]:
    """A loopback host spelled for the CORS header, or None.

    Named spellings come from a fixed table; any other IPv4 loopback address
    (127.0.0.0/8, e.g. 127.0.0.2) is rebuilt from its four integer octets.
    """
    if hostname in _LOOPBACK_HOSTS:
        return _LOOPBACK_HOSTS[hostname]
    try:
        addr = ip_address(hostname)
    except ValueError:
        return None
    if addr.version != 4 or not addr.is_loopback:
        return None
    return ".".join(str(int(octet)) for octet in addr.packed)


def cors_origin(origin: Optional[str], allowed: frozenset[str]) -> Optional[str]:
    """The value for Access-Control-Allow-Origin, or None.

    Never the request's own text: an allowed origin is answered with the copy
    the operator configured, and a loopback origin is rebuilt from fixed parts
    (scheme, a known loopback host or integer octets, an integer port). Nothing from the request
    can reach the header, so it cannot split it.
    """
    if not origin:
        return None
    configured = {o: o for o in allowed}
    if origin.lower() in configured:
        return configured[origin.lower()]
    if not _ORIGIN_SHAPE.fullmatch(origin):
        return None
    parts = urlsplit(origin)
    host = _loopback_header_host(parts.hostname or "")
    if host is None:
        return None
    scheme = "https" if parts.scheme == "https" else "http"
    try:
        port = parts.port
    except ValueError:
        return None
    return f"{scheme}://{host}" + (f":{int(port)}" if port is not None else "")


def host_allowed(host: Optional[str], port: int) -> bool:
    return host in {f"{name}:{port}" for name in LOOPBACK_NAMES}


def normalise_origin(raw: str) -> str:
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/") or parts.query:
        raise ValueError(f"not an origin (scheme://host[:port]): {raw}")
    return f"{parts.scheme}://{parts.netloc}".lower()


Runner = Callable[[list[str]], tuple[bool, str]]


def run_gittan(args: list[str]) -> tuple[bool, str]:
    """This same Gittan, in a child process, so each request is one plain CLI run."""
    cmd = [sys.executable, "-c", "import timelog_extract; timelog_extract.main()", *args]
    # report and review (which runs a report) read every source; edits are quick.
    timeout = 180 if args[:1] in (["report"], ["review"]) else 60
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return False, f"gittan took longer than {timeout} seconds"
    if done.returncode != 0:
        return False, f"{done.stdout}\n{done.stderr}".strip()
    return True, done.stdout.strip()


@dataclass
class BridgeConfig:
    port: int
    projects_config: Path
    allowed_origins: frozenset[str] = field(default_factory=frozenset)
    runner: Runner = run_gittan
    data_dir: Optional[Path] = None
    # A built web view (gittan-hive) to hand out at /, see core/serve_ui.py.
    ui_dir: Optional[Path] = None
    # Collects this device's chat sessions for /__gittan/intent (swapped in tests).
    intent_collector: Callable = default_intent_collector
    # Edits replace a whole file, so they run one at a time.
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Secret every data route needs (core/serve_token.py). None: not required (tests, embedding).
    token: Optional[str] = None


# The report cache lives in core/bridge_report_cache.py; these names stay for tests.
_REPORT_CACHE = report_cache.REPORT_CACHE
_REPORT_CACHE_MAX = report_cache.CACHE_MAX


def _data_dir(config: BridgeConfig) -> Optional[Path]:
    try:
        return config.data_dir or gittan_data_dir()
    except Exception:  # GittanHomeError and friends: run without the disk cache
        return None


def clear_report_cache(config: Optional[BridgeConfig] = None) -> None:
    report_cache.clear(_data_dir(config) if config is not None else _safe_default_data_dir())


def _safe_default_data_dir() -> Optional[Path]:
    try:
        return gittan_data_dir()
    except Exception:
        return None


def default_report_args(config: BridgeConfig) -> list[str]:
    cal_names = resolve_calendar_names(config.projects_config, _data_dir(config))
    args = report_args({}, calendar_names=cal_names)
    return [args[0], "--projects-config", str(config.projects_config), *args[1:]]


def prewarm_report(config: BridgeConfig) -> None:
    report_cache.prewarm(config.runner, _data_dir(config), default_report_args(config))


def health_payload() -> dict:
    """Who answers on this port. ``pid`` lets a newer ``gittan serve`` take over the port."""
    import os

    from core.cli_options import package_version

    return {"ok": True, "gittan": package_version(), "pid": os.getpid()}


def handle(route: str, body: dict, config: BridgeConfig) -> tuple[int, dict]:
    """(status, JSON answer) for one request. Pure apart from the runner and file reads."""
    if route == "health":
        return 200, health_payload()
    if route == "billing":
        return 200, {"ok": True, "data": build_billing(config.projects_config, config.data_dir)}
    if route == "report":
        data_dir = _data_dir(config)
        cal_names = resolve_calendar_names(config.projects_config, data_dir)
        try:
            args = report_args(body, calendar_names=cal_names)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
        args = [args[0], "--projects-config", str(config.projects_config), *args[1:]]
        default_range = body.get("from") is None and body.get("to") is None
        fetch = report_cache.fresh_report if body.get("refresh") is True else report_cache.cached_report
        answer = fetch(config.runner, data_dir, args, default_range=default_range)
        data = None
        if answer.ok:
            try:
                data = json.loads(answer.output)
            except ValueError:
                data = None
        good = answer.ok and isinstance(data, dict)
        return 200, {
            "ok": good,
            "data": data,
            "output": "" if good else answer.output[:500],
            # How old these hours are, and whether newer ones are being built (ask again shortly).
            "ageSeconds": round(answer.age_seconds, 1),
            "refreshing": answer.refreshing,
            # Older hours because building newer ones failed (the page stops waiting and says so).
            "refreshError": answer.refresh_error[:500],
            # Systems detected on this machine so the Sync button can show an accurate count.
            "syncSources": discover_sync_sources(config.projects_config, data_dir),
        }
    if route == "summarize":
        from core.summarize import SummarizeError, summarize

        try:
            return 200, summarize(body, config.data_dir)
        except SummarizeError as exc:
            return 400, {"ok": False, "error": str(exc)}
    if route == "reported":
        action = body.get("action")
        if action == "show":
            try:
                return 200, reported_show(body, config.data_dir)
            except BadRequest as exc:
                return 400, {"error": str(exc)}
        if action == "set":
            try:
                with config.lock:
                    # The cached report stays: it holds observed hours, never the confirmed ones.
                    payload, _changed = reported_set(body, config.data_dir)
            except BadRequest as exc:
                return 400, {"error": str(exc)}
            except OSError as exc:
                return 200, {"ok": False, "data": None, "output": f"Could not save reported time: {exc}"}
            return 200, payload
        return 400, {"error": "action must be show or set"}
    if route == "intent":
        action = body.get("action")
        try:
            if action == "show":
                return 200, intent_show(body, config.projects_config, config.data_dir, config.intent_collector)
            if action == "set":
                with config.lock:
                    payload = intent_set(body, config.projects_config, config.data_dir)
                clear_report_cache(config)
                return 200, payload
        except BadRequest as exc:
            return 400, {"error": str(exc)}
        except OSError as exc:
            return 200, {"ok": False, "data": None, "output": f"Could not save the binding: {exc}"}
        return 400, {"error": "action must be show or set"}
    if route == "block-edits":
        from core.bridge_block_edits import handle_block_edits

        return handle_block_edits(
            body,
            billing=lambda: build_billing(config.projects_config, config.data_dir),
            data_dir=config.data_dir,
            lock=config.lock,
        )
    if route == "invoiced":
        from core.bridge_invoiced import handle_invoiced

        return handle_invoiced(
            body,
            billing=lambda: build_billing(config.projects_config, config.data_dir),
            projects=lambda: load_projects_config_payload(config.projects_config).get("projects") or [],
            data_dir=config.data_dir,
            lock=config.lock,
        )
    if route == "git-install":
        from core.doctor_git_row import open_git_installer

        return 200, {"ok": True, "output": "", "data": {"opened": open_git_installer()}}
    if route == "backup":
        from core.data_backup import backup_filename, make_backup

        data_dir = _data_dir(config)
        if data_dir is None or not data_dir.is_dir():
            return 200, {"ok": False, "data": None, "output": "There is no Gittan data folder to copy yet."}
        try:
            with config.lock:
                content, count = make_backup(data_dir, Path(config.projects_config))
        except OSError as exc:
            return 200, {"ok": False, "data": None, "output": f"Could not read everything, so no copy was made: {exc}"}
        return 200, {"ok": True, "output": "", "data": {
            "filename": backup_filename(), "files": count, "base64": base64.b64encode(content).decode("ascii"),
        }}
    if route == "invoice-lines":
        from core.bridge_invoice_lines import handle_invoice_lines

        return handle_invoice_lines(
            body,
            billing=lambda: build_billing(config.projects_config, config.data_dir),
            data_dir=config.data_dir,
            lock=config.lock,
        )
    if route == "nocfo-invoice":
        try:
            req = parse_nocfo_request(body)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
        if req.dry_run:
            return 200, run_nocfo_invoice(req, config.projects_config, config.data_dir)
        with config.lock:
            return 200, run_nocfo_invoice(req, config.projects_config, config.data_dir)
    if route in ("nocfo-invoice/status", "doctor", "sync-sources"):
        return 405, {"error": f"use GET for {route}"}
    if route == "unmapped":
        return handle_unmapped(
            body,
            runner=config.runner,
            projects_config=str(config.projects_config),
            lock=config.lock,
            on_saved=lambda: clear_report_cache(config),
        )
    if route == "onboard":
        from core.bridge_onboard import handle_onboard

        def _after_onboard() -> None:
            clear_report_cache(config)
            clear_unmapped_cache()

        return handle_onboard(
            body,
            runner=config.runner,
            projects_config=str(config.projects_config),
            lock=config.lock,
            on_saved=_after_onboard,
        )
    if route == "calendars":
        from core.bridge_calendars import handle_calendars

        return handle_calendars(
            body,
            projects_config=config.projects_config,
            data_dir=_data_dir(config),
            lock=config.lock,
            on_saved=lambda: clear_report_cache(config),
        )
    if route == "nocfo-credentials":
        from core.nocfo_store import handle_nocfo_credentials

        return handle_nocfo_credentials(body, data_dir=_data_dir(config), lock=config.lock)
    if route == "nocfo-options":
        from core.bridge_nocfo_options import nocfo_options

        return 200, nocfo_options(_data_dir(config))
    if route == "toggl-entries":
        from core.bridge_toggl_entries import toggl_entries

        try:
            return 200, toggl_entries(body, config.projects_config)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
    if route in ("toggl-projects", "toggl-add"):
        from core.bridge_toggl_add import handle_toggl_add, toggl_projects

        try:
            if route == "toggl-projects":
                return 200, toggl_projects(config.projects_config)
            return 200, handle_toggl_add(body, config.projects_config, config.lock)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
    if route == "integration-keys":
        from core.integration_keys import handle_integration_keys

        status, answer = handle_integration_keys(
            body, data_dir=_data_dir(config), lock=config.lock, on_saved=lambda: clear_report_cache(config)
        )
        saved = answer.get("ok") and body.get("action") == "set" and body.get("service") == "cursor"
        if saved and (data_dir := _data_dir(config)) is not None:
            from core.cloud_agents import read_in_background

            read_in_background(data_dir, lambda: clear_report_cache(config))
        return status, answer
    if route == "github-accounts":
        from core.github_accounts import handle_github_accounts

        return handle_github_accounts(
            body, data_dir=_data_dir(config), lock=config.lock, on_saved=lambda: clear_report_cache(config)
        )
    if route == "cloud-automations":
        from core.bridge_automations import cloud_automations

        try:
            return 200, cloud_automations(body, config.projects_config, config.data_dir)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
    if route == "lovable-account":
        from core.bridge_lovable import handle_lovable_account

        return handle_lovable_account(
            body, data_dir=_data_dir(config), lock=config.lock, on_changed=lambda: clear_report_cache(config)
        )
    if route == "connection-check":
        from core.connection_check import handle_connection_check

        return handle_connection_check(body, data_dir=_data_dir(config))
    if route == "project-totals":
        from core.project_totals import project_totals

        return 200, {"ok": True, "data": project_totals(data_dir=config.data_dir)}
    builders = {"projects": projects_args, "customers": customers_args}
    if route not in builders:
        return 404, {"error": "unknown route"}
    try:
        args = builders[route](body)
        flag = "--config" if route == "projects" else "--projects-config"
        args = [args[0], flag, str(config.projects_config), *args[1:]]
    except BadRequest as exc:
        return 400, {"error": str(exc)}
    with config.lock:
        ok, output = config.runner(args)
    data = None
    if ok:
        try:
            data = json.loads(output)
        except ValueError:
            data = None
    good = ok and data is not None
    if good and args[0] == "projects-set" and "--dry-run" not in args:
        clear_report_cache(config)
        clear_unmapped_cache()
    return 200, {"ok": good, "data": data, "output": "" if good else output}


def handle_get(route: str, query: str, config: BridgeConfig) -> tuple[int, dict]:
    """(status, JSON answer) for read-only GET bridge routes."""
    if route == "health":
        return 200, health_payload()
    if route == "nocfo-invoice/status":
        try:
            req = parse_nocfo_status_query(query)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
        return 200, run_nocfo_invoice_status(req, config.projects_config, config.data_dir)
    if route == "doctor":
        from core.bridge_doctor import run_doctor

        return run_doctor(config.runner, query)
    if route == "sync-sources":
        sources = discover_sync_sources(config.projects_config, _data_dir(config))
        return 200, {
            "ok": True,
            "data": {
                "count": sum(1 for item in sources if item.get("ready")),
                "sources": sources,
            },
        }
    return 405, {"error": "use POST with a JSON body"}


def make_handler(config: BridgeConfig) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "gittan-serve"
        sys_version = ""

        def handle(self) -> None:
            # A page that reloads or navigates away drops its open requests. That is
            # normal, not an error worth a traceback in the terminal.
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

        def log_message(self, fmt: str, *args) -> None:  # one line per request, no bodies or query strings
            safe_path = urlsplit(self.path).path
            sys.stderr.write(f"gittan serve: {self.command} {safe_path} -> {args[1] if len(args) > 1 else ''}\n")

        def _cors(self) -> None:
            origin = cors_origin(self.headers.get("Origin"), config.allowed_origins)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _send(self, status: int, payload: dict, *, cors: bool = True) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if cors:
                self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_page(self, path: str) -> None:
            """The web view from ``config.ui_dir``, or the status page at ``/``."""
            from core.cli_options import package_version
            from core.serve_ui import content_type, status_page, ui_file, ui_ready

            status, kind, cache = 200, "text/html; charset=utf-8", "no-store"
            if ui_ready(config.ui_dir):
                hit = ui_file(config.ui_dir, path)
                if hit is None:
                    self._send(404, {"error": "not found"}, cors=False)
                    return
                found, app_page = hit
                raw = found.read_bytes()
                kind = content_type(found)
                if not app_page and path.startswith("/assets/"):
                    cache = "public, max-age=31536000, immutable"
            elif path in ("/", "/index.html"):
                from core.hive_install import INSTALLER

                raw = status_page(str(package_version()), INSTALLER).encode("utf-8")
            else:
                self._send(404, {"error": "not found"}, cors=False)
                return
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _guard(self) -> bool:
            peer = self.client_address[0]
            if not _is_loopback_host(peer):
                self._send(403, {"error": "loopback only"}, cors=False)
                return False
            if not host_allowed(self.headers.get("Host"), config.port):
                self._send(403, {"error": "unexpected Host header"}, cors=False)
                return False
            if not origin_allowed(self.headers.get("Origin"), config.allowed_origins):
                self._send(403, {"error": "this page's origin is not allowed; start gittan serve with --allow-origin"}, cors=False)
                return False
            return True

        def _token_ok(self) -> bool:
            from core.serve_token import TOKEN_HEADER, token_ok

            return token_ok(config.token, self.headers.get(TOKEN_HEADER))

        def _token_gate(self, route: str) -> bool:
            """``health`` always answers (with whether the token matched); every other route needs it."""
            if route == "health" or self._token_ok():
                return True
            self._send(401, {
                "error": "open Gittan from the link gittan serve prints (or opens) on this machine",
                "code": "token_required",
            })
            return False

        def _with_token_state(self, route: str, payload: dict) -> dict:
            if route == "health" and config.token:
                return {**payload, "tokenRequired": True, "tokenOk": self._token_ok()}
            return payload

        def _route(self) -> Optional[str]:
            path = urlsplit(self.path).path
            return path[len(ROUTE_PREFIX):] if path.startswith(ROUTE_PREFIX) else None

        def do_OPTIONS(self) -> None:  # noqa: N802 (http.server naming)
            if not self._guard():
                return
            self.send_response(204)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Gittan-Token")
            self.send_header("Access-Control-Max-Age", "600")
            # Chrome's Private Network Access: a public page may call this loopback bridge.
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._guard():
                return
            path = urlsplit(self.path).path
            if not path.startswith(ROUTE_PREFIX) and path != "/__gittan":
                self._send_page(path)
                return
            route = self._route()
            if route in GET_ROUTES:
                if not self._token_gate(route):
                    return
                status, payload = handle_get(route, urlsplit(self.path).query, config)
                self._send(status, self._with_token_state(route, payload))
                return
            self._send(405, {"error": "use POST with a JSON body"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._guard():
                return
            route = self._route()
            if route is None:
                self._send(404, {"error": "unknown route"})
                return
            if not self._token_gate(route):
                return
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                self._send(415, {"error": "Content-Type must be application/json"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self._send(413, {"error": "body too large"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._send(400, {"error": "body is not JSON"})
                return
            if not isinstance(body, dict):
                self._send(400, {"error": "body must be a JSON object"})
                return
            if (
                route in ("nocfo-credentials", "integration-keys", "github-accounts", "lovable-account")
                and body.get("action") in ("set", "clear", "connect", "count")
                and not credential_origin_allowed(self.headers.get("Origin"), config.allowed_origins, config.port)
            ):
                self._send(403, {"error": "Keys can only be changed from hive served by gittan serve"})
                return
            status, payload = handle(route, body, config)
            self._send(status, self._with_token_state(route, payload))

    return Handler


class LoopbackServer(ThreadingHTTPServer):
    """``HTTPServer`` looks up the machine's name for its address when it binds.

    Nothing here uses the name, and on a Mac the lookup can go out on the local
    network: it takes long and can make macOS ask for local network access.
    """

    def server_bind(self) -> None:
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(config: BridgeConfig) -> ThreadingHTTPServer:
    server = LoopbackServer(("127.0.0.1", config.port), make_handler(config))
    config.port = server.server_address[1]
    return server
