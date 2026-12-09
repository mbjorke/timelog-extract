"""The hours report for ``gittan serve``, kept in memory and on disk.

A 90-day ``gittan report`` reads every collector and can take a minute. The web
view should not wait for that on every load, nor after every restart of
``gittan serve``:

- A report up to ``FRESH_SECONDS`` old is answered as is.
- An older one is answered at once while one fresh build runs in the
  background (per request shape). The answer says so (``refreshing``), and the
  page asks again once it is done.
- The last report is also written to ``<gittan data dir>/cache/serve/`` (mode
  600, never leaves the machine), so the first load after a restart, or on a
  new day, shows the last known hours at once instead of a minute's wait.
- Saving projects or reported hours clears both, so an edit never shows stale.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

Runner = Callable[[list[str]], tuple[bool, str]]

# Shared with tests through core.local_bridge: key -> (time.monotonic() when built, JSON text).
REPORT_CACHE: dict[tuple[str, ...], tuple[float, str]] = {}
CACHE_LOCK = threading.Lock()
RUN_LOCK = threading.Lock()
FRESH_SECONDS = 30.0
STALE_SECONDS = 15 * 60.0
CACHE_MAX = 4
# A report on disk older than this is not shown; the page waits for a new one.
DISK_MAX_SECONDS = 7 * 24 * 3600.0
_EPOCH = 0
_REFRESHING: set[tuple[str, ...]] = set()


@dataclass
class ReportAnswer:
    ok: bool
    output: str
    age_seconds: float = 0.0
    refreshing: bool = False


def cache_dir(data_dir: Path) -> Path:
    return data_dir / "cache" / "serve"


def _disk_path(data_dir: Path, disk_name: str) -> Path:
    return cache_dir(data_dir) / f"{disk_name}.json"


def disk_name_for(key: tuple[str, ...], default_range: bool) -> str:
    """One file for the default 90-day ask (its dates move daily), else one per shape."""
    if default_range:
        return "report-default"
    return "report-" + hashlib.sha256("\0".join(key).encode("utf-8")).hexdigest()[:16]


def _read_disk(data_dir: Optional[Path], disk_name: str) -> Optional[tuple[float, str]]:
    if data_dir is None:
        return None
    try:
        saved = json.loads(_disk_path(data_dir, disk_name).read_text(encoding="utf-8"))
        built = float(saved["built"])
        output = saved["output"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    age = time.time() - built
    if not isinstance(output, str) or not 0 <= age <= DISK_MAX_SECONDS:
        return None
    return age, output


def _write_disk(data_dir: Optional[Path], disk_name: str, output: str) -> None:
    if data_dir is None:
        return
    folder = cache_dir(data_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".report-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"built": time.time(), "output": output}, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, _disk_path(data_dir, disk_name))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError:
        pass  # the cache is a convenience; the report itself was answered


def clear(data_dir: Optional[Path]) -> None:
    global _EPOCH
    with CACHE_LOCK:
        REPORT_CACHE.clear()
        _EPOCH += 1
        if data_dir is not None:
            for path in cache_dir(data_dir).glob("report-*.json"):
                path.unlink(missing_ok=True)


def _run(runner: Runner, data_dir: Optional[Path], args: list[str], key: tuple[str, ...], disk_name: str,
         *, force: bool) -> ReportAnswer:
    # Own lock: reports never overlap, and a project save is not blocked.
    with RUN_LOCK:
        with CACHE_LOCK:
            epoch = _EPOCH
            hit = REPORT_CACHE.get(key)
            if not force and hit is not None and time.monotonic() - hit[0] < FRESH_SECONDS:
                return ReportAnswer(True, hit[1], time.monotonic() - hit[0])
        ok, output = runner(args)
        if not ok:
            return ReportAnswer(ok, output)
        with CACHE_LOCK:
            if epoch == _EPOCH:
                REPORT_CACHE[key] = (time.monotonic(), output)
                while len(REPORT_CACHE) > CACHE_MAX:
                    REPORT_CACHE.pop(min(REPORT_CACHE, key=lambda k: REPORT_CACHE[k][0]))
                _write_disk(data_dir, disk_name, output)
    return ReportAnswer(ok, output)


def _refresh_in_background(runner: Runner, data_dir: Optional[Path], args: list[str], key: tuple[str, ...],
                           disk_name: str) -> None:
    def work() -> None:
        try:
            _run(runner, data_dir, args, key, disk_name, force=True)
        finally:
            with CACHE_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=work, daemon=True, name="gittan-report-refresh").start()


def cached_report(runner: Runner, data_dir: Optional[Path], args: list[str], *, default_range: bool) -> ReportAnswer:
    key = tuple(args)
    disk_name = disk_name_for(key, default_range)
    now = time.monotonic()
    with CACHE_LOCK:
        for old in [k for k, (at, _) in REPORT_CACHE.items() if now - at >= STALE_SECONDS]:
            del REPORT_CACHE[old]
        hit = REPORT_CACHE.get(key)
        from_disk = False
        if hit is not None:
            age, output = now - hit[0], hit[1]
        else:
            saved = _read_disk(data_dir, disk_name)
            if saved is None:
                age = output = None
            else:
                (age, output), from_disk = saved, True
        if output is not None:
            # A report from disk is from before a restart (or another day): always build a new one.
            refreshing = from_disk or age >= FRESH_SECONDS
            if refreshing and key not in _REFRESHING:
                _REFRESHING.add(key)
                _refresh_in_background(runner, data_dir, args, key, disk_name)
            return ReportAnswer(True, output, age, refreshing)
    return _run(runner, data_dir, args, key, disk_name, force=False)


def prewarm(runner: Runner, data_dir: Optional[Path], args: list[str]) -> None:
    """At ``gittan serve`` start: build the default report before the browser asks."""
    threading.Thread(
        target=lambda: cached_report(runner, data_dir, args, default_range=True),
        daemon=True,
        name="gittan-report-prewarm",
    ).start()
