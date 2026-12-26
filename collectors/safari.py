"""macOS Safari history collector (read-only, copy-on-lock).

Safari stores visits in ``~/Library/Safari/History.db`` using Cocoa timestamps
(seconds since 2001-01-01 UTC). The source is ``passive_context``, matching
Chrome: useful for project hints, noisy as duration proof.

Canonical source key: ``safari``. Event ``source`` label: ``Safari``.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

from collectors.ai_logs import _anchors
from collectors.chrome import (
    _with_rules,
    normalize_chrome_url,
    split_chrome_tab_title,
)
from core.sqlite_backup import backup_sqlite_db

SAFARI_SOURCE = "Safari"
SAFARI_SOURCE_KEY = "safari"

# Cocoa / CFAbsoluteTime epoch.
_COCOA_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
_COCOA_EPOCH_UNIX = _COCOA_EPOCH.timestamp()

_PERMISSION_MARKERS = (
    "operation not permitted",
    "permission denied",
    "authorization denied",
    "unable to open database file",
)


def cocoa_to_utc(visit_time: float) -> datetime:
    """Convert a Safari/Cocoa timestamp to timezone-aware UTC."""
    return datetime.fromtimestamp(_COCOA_EPOCH_UNIX + float(visit_time), tz=timezone.utc)


def utc_to_cocoa(dt: datetime) -> float:
    """Convert a datetime to Safari/Cocoa seconds."""
    return dt.astimezone(timezone.utc).timestamp() - _COCOA_EPOCH_UNIX


def safari_history_path(home: Path, override: Optional[str | Path] = None) -> Path:
    """Resolve the Safari History.db path (override, env, then the macOS default)."""
    if override:
        return Path(override).expanduser()
    env = (os.environ.get("GITTAN_SAFARI_HISTORY") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path(home) / "Library" / "Safari" / "History.db"


def safari_history_override(args=None) -> Optional[str]:
    if args is not None:
        value = str(getattr(args, "safari_history", "") or "").strip()
        if value:
            return value
    env = (os.environ.get("GITTAN_SAFARI_HISTORY") or "").strip()
    return env or None


def _is_permission_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _PERMISSION_MARKERS)


def detect_safari_history(
    home: Path,
    *,
    override: Optional[str | Path] = None,
    platform: Optional[str] = None,
) -> tuple[Optional[Path], str]:
    """Return ``(path, status)``. ``status`` is ``ok`` or a human reason."""
    host = platform if platform is not None else sys.platform
    path = safari_history_path(home, override)
    has_override = bool(override) or bool((os.environ.get("GITTAN_SAFARI_HISTORY") or "").strip())
    try:
        exists = path.exists()
    except PermissionError:
        return None, "Full Disk Access required"
    except OSError as exc:
        if _is_permission_error(exc):
            return None, "Full Disk Access required"
        return None, f"Safari history unreadable: {exc}"
    if host != "darwin" and not has_override and not exists:
        return None, "Safari history is only available on macOS"
    if not exists:
        return None, "Safari history database not found"
    try:
        with open(path, "rb"):
            pass
    except PermissionError:
        return None, "Full Disk Access required"
    except OSError as exc:
        if _is_permission_error(exc):
            return None, "Full Disk Access required"
        return None, f"Safari history unreadable: {exc}"
    return path, "ok"


def _safari_sidecar_fingerprint(source_path: Path) -> tuple:
    parts = []
    for path in (source_path, Path(str(source_path) + "-wal"), Path(str(source_path) + "-shm")):
        try:
            stat = path.stat()
            parts.append((path.name, stat.st_mtime_ns, stat.st_size))
        except OSError:
            parts.append((path.name, None, None))
    return tuple(parts)


def _copy_safari_sidecars(source_path: Path, dest: Path) -> None:
    shutil.copy2(source_path, dest)
    for suffix in ("-wal", "-shm"):
        side = Path(str(source_path) + suffix)
        dest_side = Path(str(dest) + suffix)
        try:
            sidecar_exists = side.exists()
        except OSError:
            sidecar_exists = False
        if sidecar_exists:
            shutil.copy2(side, dest_side)
        elif dest_side.exists():
            dest_side.unlink()


def _backup_safari_db(source_path: Path, dest: Path, timeout_s: float = 1.0) -> bool:
    """Return True when the Online Backup API finishes before ``timeout_s``."""
    outcome: dict[str, BaseException | bool] = {}

    def _run() -> None:
        try:
            backup_sqlite_db(source_path, str(dest))
            outcome["ok"] = True
        except BaseException as exc:  # noqa: BLE001 - surfaced to the waiter
            outcome["error"] = exc

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(timeout_s)
    return bool(outcome.get("ok")) and not worker.is_alive()


@contextmanager
def _safari_sqlite_snapshot(source_path: Path) -> Iterator[str]:
    """Prefer a SQLite online backup; fall back to a retried sidecar copy.

    Safari can hold an exclusive lock, and ``backup()`` then blocks instead of
    failing. A short wait keeps collection moving, then a fingerprint-checked
    copy of ``History.db`` plus WAL/SHM avoids opening the live file.
    """
    tmpdir = tempfile.mkdtemp(prefix="gittan-safari-")
    dest = Path(tmpdir) / "History.db"
    try:
        if not _backup_safari_db(source_path, dest):
            # A slow backup may still be writing its file and journal. Copy to
            # a new name, so SQLite never applies that journal to this copy.
            dest = Path(tmpdir) / "History-copy.db"
            for _ in range(3):
                before = _safari_sidecar_fingerprint(source_path)
                _copy_safari_sidecars(source_path, dest)
                if _safari_sidecar_fingerprint(source_path) == before:
                    break
        yield str(dest)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def safari_source_enabled(
    args,
    home: Path,
    *,
    platform: Optional[str] = None,
) -> tuple[bool, Optional[str], Optional[Path]]:
    """Enablement for ``--safari-source auto/on/off``.

    ``auto`` runs when History.db is present (or an override path is set).
    ``on`` stays enabled so a missing prerequisite is reported by the collector.
    ``off`` reads nothing.
    """
    mode = str(getattr(args, "safari_source", "auto") or "auto").strip().lower()
    if mode not in {"auto", "on", "off"}:
        mode = "auto"
    if mode == "off":
        return False, "Consent/source setting disabled", None
    override = safari_history_override(args)
    path, status = detect_safari_history(home, override=override, platform=platform)
    if status == "ok":
        return True, None, path
    # Explicit off is the only consent disable. Missing or unreadable history
    # stays enabled so the collector can fail visibly and shadow-log replay
    # can restore saved Safari events.
    if status == "Safari history is only available on macOS":
        return False, status, path
    return True, status, path


def query_safari(history_path: Path, dt_from: datetime, dt_to: datetime):
    """Read Safari visits in ``[dt_from, dt_to]`` from a copied SQLite DB."""
    # Without Full Disk Access, macOS refuses even to say whether the file exists.
    try:
        found = history_path.exists()
    except OSError as exc:
        reason = "Full Disk Access required" if _is_permission_error(exc) else f"Safari history unreadable: {exc}"
        raise RuntimeError(reason) from exc
    if not found:
        raise RuntimeError("Safari history database not found")
    start_cocoa = utc_to_cocoa(dt_from)
    end_cocoa = utc_to_cocoa(dt_to)
    try:
        with _safari_sqlite_snapshot(history_path) as tmp_path:
            conn = sqlite3.connect(tmp_path)
            try:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT v.visit_time, i.url, v.title
                    FROM history_visits v
                    JOIN history_items i ON v.history_item = i.id
                    WHERE v.visit_time BETWEEN ? AND ?
                    ORDER BY v.visit_time
                    """,
                    (start_cocoa, end_cocoa),
                )
                return cursor.fetchall()
            finally:
                conn.close()
    except RuntimeError:
        raise
    except Exception as exc:
        if _is_permission_error(exc):
            raise RuntimeError("Full Disk Access required") from exc
        raise RuntimeError(f"Safari history: {exc}") from exc


def _thin_safari_rows(rows, collapse_minutes):
    if collapse_minutes <= 0 or not rows:
        return rows
    window_s = collapse_minutes * 60
    out = []
    last_emit_ts_by_norm = {}
    for visit_time, url, title in rows:
        ts = cocoa_to_utc(visit_time)
        norm = normalize_chrome_url(url)
        if not norm:
            out.append((visit_time, url, title))
            continue
        prev = last_emit_ts_by_norm.get(norm)
        if prev is not None and (ts - prev).total_seconds() < window_s:
            continue
        last_emit_ts_by_norm[norm] = ts
        out.append((visit_time, url, title))
    return out


def collect_safari(
    profiles,
    dt_from,
    dt_to,
    collapse_minutes,
    home,
    classify_project: Callable,
    make_event: Callable,
    include_all: bool = False,
    history_path: Optional[str | Path] = None,
    contains_url: str | None = None,
):
    """Collect Safari visits in the requested window.

    Raises ``RuntimeError`` when the database is missing, unreadable, or blocked
    by Full Disk Access, so ``collector_status`` can show the failure.
    """
    path = safari_history_path(home, history_path)
    if not include_all:
        keywords = [
            kw
            for profile in profiles
            for kw in (
                list(profile.get("match_terms", []))
                + list(profile.get("tracked_urls", []))
                + [profile.get("name", "")]
            )
            if kw
        ]
        if not keywords:
            return []
    rows = query_safari(path, dt_from, dt_to)
    if include_all:
        needle = (contains_url or "").lower()
        filtered = [row for row in rows if needle in (row[1] or "").lower()]
    else:
        keywords = sorted(
            {
                kw.lower()
                for profile in profiles
                for kw in (
                    list(profile.get("match_terms", []))
                    + list(profile.get("tracked_urls", []))
                    + [profile.get("name", "")]
                )
                if kw
            }
        )
        if not keywords:
            return []
        filtered = []
        for visit_time, url, title in rows:
            hay = f"{url or ''} {title or ''}".lower()
            if any(kw in hay for kw in keywords):
                filtered.append((visit_time, url, title))
    filtered = _thin_safari_rows(filtered, collapse_minutes)
    results = []
    for visit_time, url, title in filtered:
        ts = cocoa_to_utc(visit_time)
        if ts < dt_from.astimezone(timezone.utc) or ts > dt_to.astimezone(timezone.utc):
            continue
        page_label, page_tail = split_chrome_tab_title((title or "").strip(), url=url or "")
        if include_all:
            detail = (f"{page_tail} — {url}".strip(" —") if url else page_tail)[:240]
        else:
            detail = (page_tail or url or "")[:240]
        project = classify_project(f"{url} {title}", profiles)
        anchors = _anchors(label=page_label) if page_label else None
        event = make_event(SAFARI_SOURCE, ts, detail, project, anchors=anchors)
        results.append(_with_rules(event, url or "", title or "", profiles))
    return results
