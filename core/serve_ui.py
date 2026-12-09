"""The web view and the port, for `gittan serve`.

``gittan serve`` can hand out the Gittan web view (gittan-hive) itself, from a
built copy on this machine (``~/.gittan/hive`` by default, or ``--ui DIR``).
Then one address, http://127.0.0.1:8787, is the whole app, and the page and
the bridge share an origin. Without a built copy, ``/`` is a short status page.

When the port is taken by an earlier ``gittan serve`` (another terminal, an
older version), the new one takes over: it asks the old one who it is, stops
it, and listens in its place. A port held by anything else is left alone.
"""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import signal
import subprocess
import time
import urllib.request
from html import escape
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote

DEFAULT_UI_DIRNAME = "hive"


def default_ui_dir() -> Path:
    home = os.environ.get("GITTAN_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".gittan"
    return base / DEFAULT_UI_DIRNAME


def ui_ready(ui_dir: Optional[Path]) -> bool:
    return bool(ui_dir) and (ui_dir / "index.html").is_file()


def _inside(root: Path, path: Path) -> Optional[Path]:
    """``path`` resolved, if it is a regular, non-hidden file under ``root``; else None."""
    real = path.resolve()
    if root not in real.parents or not real.is_file():
        return None
    if any(part.startswith(".") for part in real.relative_to(root).parts):
        return None
    return real


def ui_file(ui_dir: Path, url_path: str) -> Optional[tuple[Path, bool]]:
    """(file, is_app_page) for a GET path inside ``ui_dir``, or None.

    A path that names no file, has no extension and is not under ``assets/`` is
    a page of the single-page app, so it gets ``index.html`` (``is_app_page``).
    Every file handed out, index files included, is resolved and checked to be
    inside ``ui_dir``: nothing outside it is served, symlinks included.
    """
    root = ui_dir.resolve()
    rel = unquote(url_path).lstrip("/")
    if "\0" in rel or "\\" in rel:
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith(".") for p in parts):
        return None
    target = root.joinpath(*parts) if parts else root
    real_target = target.resolve()
    if real_target != root and root not in real_target.parents:
        return None
    if real_target.is_file():
        found = _inside(root, real_target)
        return (found, False) if found else None
    if real_target.is_dir():
        found = _inside(root, real_target / "index.html")
        if found:
            return found, True
    if (parts and "." in parts[-1]) or (parts and parts[0] == "assets"):
        return None  # a missing asset is a 404, not the app
    found = _inside(root, root / "index.html")
    return (found, True) if found else None


def content_type(path: Path) -> str:
    kind, _ = mimetypes.guess_type(path.name)
    if path.suffix == ".js" or path.suffix == ".mjs":
        kind = "text/javascript"
    kind = kind or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith("text/") or kind in ("application/json", "image/svg+xml") else kind


STATUS_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Gittan serve</title>
<meta name="viewport" content="width=device-width, initial-scale=1">{refresh}
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:3rem auto;padding:0 1rem;color:#1e293b}}
code,pre{{background:#f1f5f9;padding:.1rem .3rem;border-radius:4px}}pre{{padding:.6rem;white-space:pre-wrap}}</style></head>
<body><h1>{title}</h1>
<p>Gittan {version}, on this computer only. Your data stays in <code>~/.gittan</code>.</p>
{body}
<p>Keep the terminal with <code>gittan serve</code> open while you work. Ctrl-C there stops it.</p>
</body></html>
"""


def status_page(version: str, installer=None) -> str:
    """The page at / until the web view is installed; follows a background install."""
    state = getattr(installer, "state", "idle")
    source = escape(str(getattr(installer, "source", "") or ""))
    refresh, title = "", "Gittan serve is running"
    download = getattr(installer, "kind", "build") == "download"
    if state in ("installing", "done"):
        refresh = '\n<meta http-equiv="refresh" content="4">'
        title = "Setting up the Gittan web view"
        body = ("<p>Downloading it and checking its checksum. This takes a few seconds; "
                "this page opens the app by itself when it is ready.</p>" if download else
                f"<p>Building it from <code>{source}</code>. This takes a minute or two the first time; "
                "this page opens the app by itself when it is ready.</p>")
    elif state == "failed" and download:
        detail = escape(getattr(installer, "detail", ""))
        body = (f"<p>Downloading the web view did not work:</p><pre>{detail}</pre>"
                "<p>Check the internet connection, then run <code>gittan hive-install</code> and reload this page.</p>")
    elif state == "failed":
        detail = escape(getattr(installer, "detail", ""))
        body = (f"<p>Building the web view from <code>{source}</code> did not work:</p><pre>{detail}</pre>"
                f"<p>Fix it there, then run <code>npm run hive:install</code> in that folder and reload this page.</p>")
    else:
        body = ("<p>The web view is not installed yet. Run <code>gittan hive-install</code>, "
                "or start <code>gittan serve --hive-src &lt;your gittan-hive folder&gt;</code> once, then reload this page.</p>")
    return STATUS_PAGE.format(version=escape(version), refresh=refresh, title=title, body=body)


# --- taking over the port ------------------------------------------------------

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe(port: int, timeout: float = 2.0) -> Optional[dict]:
    """The health answer of a Gittan bridge on this port, or None if something else (or nothing) is there."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/__gittan/health",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _NO_PROXY.open(req, timeout=timeout) as res:
            body = json.loads(res.read(4096) or b"null")
    except (OSError, ValueError):
        return None
    if isinstance(body, dict) and body.get("ok") is True and isinstance(body.get("gittan"), str):
        return body
    return None


def listening_pid(port: int) -> Optional[int]:
    """The process listening on 127.0.0.1:<port>, via lsof (macOS, most Linux). None if unknown."""
    lsof = shutil.which("lsof")
    if not lsof:
        return None
    try:
        done = subprocess.run(
            [lsof, "-nP", "-t", f"-iTCP@127.0.0.1:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    pids = {int(x) for x in done.stdout.split() if x.isdigit()}
    return pids.pop() if len(pids) == 1 else None


def process_command(pid: int) -> str:
    """The command line of ``pid`` (``ps``, macOS and Linux), or ''."""
    ps = shutil.which("ps")
    if not ps:
        return ""
    try:
        done = subprocess.run([ps, "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip()


def _is_gittan_serve(command: str) -> bool:
    return "serve" in command and any(name in command for name in ("gittan", "timelog_extract", "timelog-extract"))


def verified_pid(
    port: int,
    claimed: object,
    pid_fn: Callable[[int], Optional[int]] = listening_pid,
    command_fn: Callable[[int], str] = process_command,
) -> Optional[int]:
    """The pid of the Gittan bridge listening on ``port``, only when it can be confirmed.

    The listener's pid comes from the system (lsof), never from the health
    answer; when the health answer names a pid, it must be the same one.
    Without lsof nothing is stopped, and the person is told to restart by hand.
    The process must also look like ``gittan serve``.
    """
    listener = pid_fn(port)
    if listener is None:
        return None  # no system answer (no lsof): never act on the claim alone
    if claimed is not None and claimed != listener:
        return None
    if not isinstance(listener, int) or listener <= 1 or listener == os.getpid():
        return None
    return listener if _is_gittan_serve(command_fn(listener)) else None


def take_over(
    port: int,
    *,
    probe_fn: Callable[[int], Optional[dict]] = probe,
    pid_fn: Callable[[int], Optional[int]] = listening_pid,
    command_fn: Callable[[int], str] = process_command,
    kill_fn: Callable[[int, int], None] = os.kill,
    wait_seconds: float = 150.0,
    say: Callable[[str], None] = lambda _msg: None,
) -> tuple[bool, str]:
    """Stop an earlier ``gittan serve`` on ``port``. (stopped, message for the person).

    The earlier one gets SIGTERM; a current ``gittan serve`` then stops taking
    requests and finishes any save or NoCFO draft in flight before it exits
    (see ``serve_until_stopped``), so this waits for it.
    """
    found = probe_fn(port)
    if found is None:
        return False, (
            f"Port {port} is used by another program, not Gittan. "
            f"Start Gittan on another port: gittan serve --port {port + 1}"
        )
    pid = verified_pid(port, found.get("pid"), pid_fn, command_fn)
    if pid is None:
        return False, (
            f"Gittan {found['gittan']} is already running on http://127.0.0.1:{port} and the web view can use it. "
            "To restart it, press Ctrl-C in its terminal and run gittan serve again."
        )
    say(f"Stopping the earlier Gittan {found['gittan']} (process {pid}) once it has finished any save...")
    try:
        kill_fn(pid, signal.SIGTERM)
    except OSError:
        return False, (
            f"Gittan {found['gittan']} is already running on http://127.0.0.1:{port} (process {pid}) "
            "and could not be stopped from here. The web view can use it as it is."
        )
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if probe_fn(port) is None:
            return True, f"Took over port {port} from the earlier Gittan (process {pid})."
        time.sleep(0.2)
    return False, f"The earlier Gittan (process {pid}) did not stop in time. Try again in a moment."


def serve_until_stopped(server, lock, *, grace_seconds: float = 120.0) -> None:
    """Serve until Ctrl-C or SIGTERM, then let a save or NoCFO draft in flight finish.

    SIGTERM (how a newer ``gittan serve`` takes over the port) stops the
    server taking requests. Writes (project and customer edits, confirmed
    hours, NoCFO drafts) all run under ``lock``, so the main thread then waits
    for it, up to ``grace_seconds``, and keeps it until the process exits: a
    request worker is a daemon thread, and nothing may be half written when the
    interpreter stops it.
    """
    import threading

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        lock.acquire(timeout=grace_seconds)
        server.server_close()
