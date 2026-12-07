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


def ui_file(ui_dir: Path, url_path: str) -> Optional[Path]:
    """The file for a GET path inside ``ui_dir``, or None.

    A path that names no file and has no extension is a page of the single-page
    app, so it gets ``index.html``. Nothing outside ``ui_dir`` is ever served,
    symlinks included.
    """
    root = ui_dir.resolve()
    rel = unquote(url_path).lstrip("/")
    if "\0" in rel or "\\" in rel:
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith(".") for p in parts):
        return None
    candidate = (root.joinpath(*parts) if parts else root).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    if candidate.is_file():
        return candidate
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate / "index.html"
    if parts and "." in parts[-1]:
        return None  # a missing asset is a 404, not the app
    index = root / "index.html"
    return index if index.is_file() else None


def content_type(path: Path) -> str:
    kind, _ = mimetypes.guess_type(path.name)
    if path.suffix == ".js" or path.suffix == ".mjs":
        kind = "text/javascript"
    kind = kind or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith("text/") or kind in ("application/json", "image/svg+xml") else kind


STATUS_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Gittan serve</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:3rem auto;padding:0 1rem;color:#1e293b}}
code{{background:#f1f5f9;padding:.1rem .3rem;border-radius:4px}}</style></head>
<body><h1>Gittan serve is running</h1>
<p>Version {version}, on this computer only. Your data stays in <code>~/.gittan</code>.</p>
<p>The web view is not installed here yet. In your gittan-hive folder, run
<code>npm run hive:install</code> once, then reload this page.</p>
<p>Keep the terminal with <code>gittan serve</code> open while you work. Ctrl-C there stops it.</p>
</body></html>
"""


def status_page(version: str) -> str:
    return STATUS_PAGE.format(version=escape(version))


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


def take_over(
    port: int,
    *,
    probe_fn: Callable[[int], Optional[dict]] = probe,
    pid_fn: Callable[[int], Optional[int]] = listening_pid,
    kill_fn: Callable[[int, int], None] = os.kill,
    wait_seconds: float = 5.0,
) -> tuple[bool, str]:
    """Stop an earlier ``gittan serve`` on ``port``. (stopped, message for the person)."""
    found = probe_fn(port)
    if found is None:
        return False, (
            f"Port {port} is used by another program, not Gittan. "
            f"Start Gittan on another port: gittan serve --port {port + 1}"
        )
    pid = found.get("pid") if isinstance(found.get("pid"), int) else None
    pid = pid or pid_fn(port)
    if not pid or pid == os.getpid():
        return False, (
            f"Gittan {found['gittan']} is already running on http://127.0.0.1:{port} and the web view can use it. "
            "To restart it, press Ctrl-C in its terminal and run gittan serve again."
        )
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
            return True, f"Stopped the earlier Gittan {found['gittan']} (process {pid}) and took over port {port}."
        time.sleep(0.2)
    return False, f"The earlier Gittan (process {pid}) did not stop in time. Try again in a moment."
