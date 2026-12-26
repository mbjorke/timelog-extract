"""The hours report for ``gittan serve``, kept in memory and on disk.

A 90-day ``gittan report`` reads every collector and can take a minute. The web
view should not wait for that on every load, nor after every restart of
``gittan serve``:

- A report up to ``FRESH_SECONDS`` old is answered as is.
- An older one is answered at once while one fresh build runs in the
  background (per request shape). The answer says so (``refreshing``), and the
  page asks again once it is done.
- The last report is also written to ``serve/`` in Gittan's cache folder (mode
  600, never leaves the machine), so the first load after a restart, or on a
  new day, shows the last known hours at once instead of a minute's wait.
- Saving projects, bindings or calendars clears both, so an edit never shows
  stale. Confirming hours does not: the report holds observed hours only.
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

from core.config import cache_root, private_cache_root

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
# Why the last background build failed, per request shape; told once, then a new build is tried.
_REFRESH_FAILED: dict[tuple[str, ...], str] = {}


@dataclass
class ReportAnswer:
    ok: bool
    output: str
    age_seconds: float = 0.0
    refreshing: bool = False
    # Set when these are older hours because building newer ones failed.
    refresh_error: str = ""


def cache_dir(data_dir: Path) -> Path:
    return cache_root(data_dir) / "serve"


def _disk_path(data_dir: Path, disk_name: str) -> Path:
    return cache_dir(data_dir) / f"{disk_name}.json"


# At most this many report files are kept on disk (the default ask plus a few explicit ranges).
DISK_MAX_FILES = 6


def _without_dates(key: tuple[str, ...]) -> tuple[str, ...]:
    out: list[str] = []
    skip = False
    for part in key:
        if skip:
            skip = False
            continue
        if part in ("--from", "--to"):
            skip = True
            continue
        out.append(part)
    return tuple(out)


def disk_name_for(key: tuple[str, ...], default_range: bool) -> str:
    """One file per request shape. The default 90-day ask ignores its dates (they move daily)
    but keeps everything else, such as the projects config, so another config never shows these hours."""
    if default_range:
        return "report-default-" + hashlib.sha256("\0".join(_without_dates(key)).encode("utf-8")).hexdigest()[:16]
    return "report-" + hashlib.sha256("\0".join(key).encode("utf-8")).hexdigest()[:16]


def _prune_disk(folder: Path, keep: Path) -> None:
    """Drop expired report files and keep only the newest ``DISK_MAX_FILES``."""
    now = time.time()
    files = []
    for path in folder.glob("report-*.json"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if path != keep and now - mtime > DISK_MAX_SECONDS:
            path.unlink(missing_ok=True)
        else:
            files.append((mtime, path))
    files.sort(reverse=True)
    for _, path in files[DISK_MAX_FILES:]:
        if path != keep:
            path.unlink(missing_ok=True)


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


def _without_excerpts(output: str) -> Optional[str]:
    """The report without chat excerpts, or None when it cannot be read.

    The data directory can be a git repository that is pushed, and the person agreed
    to excerpts on this computer only. The next build has them again.
    """
    if '"excerpt"' not in output:
        return output

    def strip(node: object) -> None:
        if isinstance(node, dict):
            node.pop("excerpt", None)
            node = list(node.values())
        if isinstance(node, list):
            for item in node:
                strip(item)

    try:
        report = json.loads(output)
    except ValueError:
        return None
    strip(report)
    return json.dumps(report, ensure_ascii=False)


def _write_disk(data_dir: Optional[Path], disk_name: str, output: str) -> None:
    kept = _without_excerpts(output)
    if data_dir is None or kept is None:
        return
    folder = cache_dir(data_dir)
    try:
        private_cache_root(data_dir)
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".report-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"built": time.time(), "output": kept}, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, _disk_path(data_dir, disk_name))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        _prune_disk(folder, _disk_path(data_dir, disk_name))
    except OSError:
        pass  # the cache is a convenience; the report itself was answered


def clear(data_dir: Optional[Path]) -> None:
    global _EPOCH
    with CACHE_LOCK:
        REPORT_CACHE.clear()
        _REFRESH_FAILED.clear()
        _EPOCH += 1
        if data_dir is not None:
            for path in cache_dir(data_dir).glob("report-*.json"):
                path.unlink(missing_ok=True)


def _run(runner: Runner, data_dir: Optional[Path], args: list[str], key: tuple[str, ...], disk_name: str,
         *, force: bool, record_failure: bool = False) -> ReportAnswer:
    # Own lock: reports never overlap, and a project save is not blocked.
    with RUN_LOCK:
        with CACHE_LOCK:
            epoch = _EPOCH
            hit = REPORT_CACHE.get(key)
            if not force and hit is not None and time.monotonic() - hit[0] < FRESH_SECONDS:
                return ReportAnswer(True, hit[1], time.monotonic() - hit[0])
        ok, output = runner(args)
        if not ok:
            if record_failure:
                with CACHE_LOCK:
                    if epoch == _EPOCH:
                        _REFRESH_FAILED[key] = output[-500:] or "gittan report failed"
            return ReportAnswer(ok, output)
        with CACHE_LOCK:
            _REFRESH_FAILED.pop(key, None)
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
            _run(runner, data_dir, args, key, disk_name, force=True, record_failure=True)
        finally:
            with CACHE_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=work, daemon=True, name="gittan-report-refresh").start()


def fresh_report(runner: Runner, data_dir: Optional[Path], args: list[str], *, default_range: bool) -> ReportAnswer:
    """Bypass both memory and disk caches to collect fresh data now."""
    key = tuple(args)
    disk_name = disk_name_for(key, default_range)
    return _run(runner, data_dir, args, key, disk_name, force=True, record_failure=False)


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
            failed = _REFRESH_FAILED.pop(key, None)
            if failed is not None:
                # Say once that newer hours could not be built; the next ask tries again.
                return ReportAnswer(True, output, age, False, failed)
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
