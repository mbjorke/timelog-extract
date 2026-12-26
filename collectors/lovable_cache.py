"""Lovable Desktop Chromium cache evidence (GH-145): mtimes + project titles."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import unquote_plus

from collectors.lovable_desktop import (
    _LOVABLE_PROJECT_UUID_RE,
    SOURCE_NAME,
    _canonicalize_lovable_storage_url,
    _extract_lovable_urls,
    _filter_lovable_storage_urls,
    _format_lovable_event_detail,
    _is_analytics_uuid_context,
    _lovable_project_uuid_key,
    _synthetic_lovable_project_url,
    _trim_lovable_url_blob_suffix,
    lovable_desktop_root,
)
from collectors.lovable_merge import _merge_storage_events, is_plausible_lovable_project_uuid
from core.chromium_cache import CODEC_REINSTALL_HINT, codec_available, read_cache_entry
from core.config import cache_root, gittan_data_dir, private_cache_root
from core.integration_keys import StoreError, write_private_json

_PROJECTS_SEARCH_MARKER = "projects/search"
_CACHE_MAX_FILE_BYTES = 5 * 1024 * 1024
_CACHE_MAX_SCAN_BYTES = 50 * 1024 * 1024
_TITLE_INDEX_VERSION = 1
# Files touched shortly before the last scan are read again: Lovable may still
# have been writing them.
_TITLE_RESCAN_SECONDS = 120.0
# Stronger than ambient Chromium heat: project workspace / chat / edit / prompt
# traffic. Bare host or network-state mtimes alone stay presence-only (GH-448).
_CACHE_STRONG_ACTIVITY_MARKERS = (
    b"/chat",
    b"/chats",
    b"/edit",
    b"/edits",
    b"prompt",
    b"tiba=",
)
_TIBA_RE = re.compile(
    r"projects/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})[^\"']*tiba=([^&\s\"']+)",
    re.IGNORECASE,
)


def lovable_cache_dirs(home: Path) -> list[Path]:
    root = lovable_desktop_root(home)
    return [
        root / "Cache" / "Cache_Data",
        root / "Code Cache" / "js",
    ]


def lovable_desktop_has_cache_signals(home: Path) -> bool:
    for path in lovable_cache_dirs(home):
        if not path.is_dir():
            continue
        try:
            next(path.iterdir())
            return True
        except StopIteration:
            continue
        except OSError:
            continue
    return False


def lovable_cache_status(home: Path) -> tuple[bool, str]:
    """(usable, reason) for ``gittan doctor``."""
    cache_dir = lovable_desktop_root(home) / "Cache" / "Cache_Data"
    if not cache_dir.is_dir():
        return False, "No Lovable cache directory yet (open Lovable Desktop once)"
    if not any(cache_dir.glob("*_0")):
        return False, "No cache entries yet"
    if not codec_available()["brotli"]:
        return True, (
            f"Cache present; brotli missing — project titles limited ({CODEC_REINSTALL_HINT})"
        )
    titles = load_lovable_project_titles(home)
    if titles:
        return True, f"Cache readable ({len(titles)} project titles from projects/search)"
    return True, "Cache readable; projects/search title map not cached yet"


def _cache_files(cache_dir: Path) -> list[tuple[str, os.stat_result]]:
    """Name and stat of each regular file, with one stat call per file.

    A real cache can hold over 100,000 files, so extra calls per file are felt.
    """
    files: list[tuple[str, os.stat_result]] = []
    try:
        with os.scandir(cache_dir) as entries:
            for entry in entries:
                if cache_dir.name == "Cache_Data" and not entry.name.endswith("_0"):
                    continue
                try:
                    if entry.is_file():
                        files.append((entry.name, entry.stat()))
                except OSError:
                    continue
    except OSError:
        return []
    return files


def _index_data_dir(home: Path) -> Path:
    # The person's own home follows $GITTAN_HOME; any other home keeps its own index.
    return gittan_data_dir() if Path(home) == Path.home() else gittan_data_dir(home)


def _title_index_path(home: Path) -> Path:
    return cache_root(_index_data_dir(home)) / "lovable-titles.json"


def _read_title_index(path: Path, cache_dir: Path) -> tuple[dict[str, tuple[str, float]], float]:
    """Remembered titles, each with the time of its response, and the time up to which files are read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, 0.0
    if (
        not isinstance(data, dict)
        or data.get("version") != _TITLE_INDEX_VERSION
        or data.get("source") != str(cache_dir)
    ):
        return {}, 0.0
    titles, read_until = data.get("titles"), data.get("read_until")
    if not isinstance(titles, dict) or isinstance(read_until, bool) or not isinstance(read_until, (int, float)):
        return {}, 0.0
    if read_until > time.time():  # the clock was moved back; do not skip files
        return {}, 0.0
    try:
        return {str(uuid): (str(title), float(seen)) for uuid, (title, seen) in titles.items()}, float(read_until)
    except (TypeError, ValueError):
        return {}, 0.0


def _titles_from_search_body(body: bytes) -> dict[str, str]:
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    projects = data.get("projects") if isinstance(data, dict) else data
    titles: dict[str, str] = {}
    for row in projects if isinstance(projects, list) else []:
        if not isinstance(row, dict):
            continue
        uuid = str(row.get("id") or "").strip().lower()
        name = str(row.get("display_name") or "").strip()
        if uuid and name:
            titles[uuid] = name
    return titles


def load_lovable_project_titles(home: Path, *, raw_cache: dict | None = None) -> dict[str, str]:
    """UUID → display_name from cached ``projects/search`` responses.

    Opening every cache file takes tens of seconds on a well-used Mac, so the
    titles are remembered in Gittan's cache folder and only files changed
    since the last scan are read. The newest response wins, and a title stays
    known after Lovable has dropped its cache file.

    ``raw_cache``, when given, is shared with ``collect_lovable_cache_events``
    so a file read here is not read from disk again there.
    """
    cache_dir = lovable_desktop_root(home) / "Cache" / "Cache_Data"
    if not cache_dir.is_dir():
        return {}
    index_path = _title_index_path(home)
    titles, read_until = _read_title_index(index_path, cache_dir)
    started = time.time()
    changed = [(stat.st_mtime, name) for name, stat in _cache_files(cache_dir) if stat.st_mtime >= read_until]
    for mtime, name in sorted(changed):
        entry = read_cache_entry(cache_dir / name, key_substr=_PROJECTS_SEARCH_MARKER, raw_cache=raw_cache)
        if entry is not None:
            for uuid, title in _titles_from_search_body(entry.body).items():
                # An older response can be read again after the newer one is gone.
                if uuid not in titles or mtime >= titles[uuid][1]:
                    titles[uuid] = (title, mtime)
    # Without brotli the responses could not be read: scan again once it is there.
    if changed and codec_available()["brotli"]:
        try:
            private_cache_root(_index_data_dir(home))
            write_private_json(
                index_path,
                {
                    "version": _TITLE_INDEX_VERSION,
                    "source": str(cache_dir),
                    "read_until": started - _TITLE_RESCAN_SECONDS,
                    "titles": titles,
                },
                index_path.name,
            )
        except (OSError, StoreError):
            pass  # only a speed-up; the next report scans again
    return {uuid: title for uuid, (title, _seen) in titles.items()}


def _tiba_titles_from_bytes(raw: bytes) -> dict[str, str]:
    text = raw.decode("utf-8", "ignore")
    titles: dict[str, str] = {}
    for match in _TIBA_RE.finditer(text):
        uuid = match.group(1).lower()
        title = unquote_plus(match.group(2).replace("+", " ")).strip()
        if title:
            titles[uuid] = title
    return titles


def _extract_cache_uuids(raw: bytes) -> list[str]:
    """Legacy bare-UUID scan (tests / debug). Prefer ``_project_uuids_from_cache_activity``."""
    text = raw.decode("utf-8", "ignore")
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _LOVABLE_PROJECT_UUID_RE.finditer(text):
        uuid = match.group(1).lower()
        if uuid in seen:
            continue
        if not is_plausible_lovable_project_uuid(uuid):
            continue
        if _is_analytics_uuid_context(text, match.start(), match.end()):
            continue
        seen.add(uuid)
        ordered.append(uuid)
    return ordered


def _project_uuids_from_cache_activity(
    raw: bytes,
    *,
    tiba_titles: dict[str, str] | None = None,
) -> list[str]:
    """UUIDs from project hosts / ``/projects/<uuid>`` / tiba= — not bare binary tokens."""
    if _PROJECTS_SEARCH_MARKER.encode("ascii") in raw[: min(len(raw), 65_536)]:
        # projects/search bodies feed the title map only; do not emit one row per catalog id.
        return []
    seen: set[str] = set()
    ordered: list[str] = []

    def _admit(uuid: str) -> None:
        if not uuid or uuid in seen or not is_plausible_lovable_project_uuid(uuid):
            return
        seen.add(uuid)
        ordered.append(uuid)

    urls = _filter_lovable_storage_urls(
        _extract_lovable_urls(raw),
        lovable_noise_profile="balanced",
    )
    for url in urls:
        trimmed = _canonicalize_lovable_storage_url(_trim_lovable_url_blob_suffix(url))
        _admit(_lovable_project_uuid_key(trimmed))
        for match in _LOVABLE_PROJECT_UUID_RE.finditer(trimmed):
            # lovable.dev/projects/<uuid> activity URLs (no project-host subdomain).
            if "/projects/" in trimmed.lower():
                _admit(match.group(1).lower())
    titles = tiba_titles if tiba_titles is not None else _tiba_titles_from_bytes(raw)
    for uuid in titles:
        _admit(uuid)
    return ordered


def _cache_url_belongs_to_uuid(url: str, uuid: str) -> bool:
    """Whether a Lovable URL is evidence for this project UUID (not a sibling)."""
    uuid_l = (uuid or "").strip().lower()
    if not uuid_l:
        return False
    trimmed = _canonicalize_lovable_storage_url(_trim_lovable_url_blob_suffix(url))
    url_l = trimmed.lower()
    if _lovable_project_uuid_key(trimmed) == uuid_l:
        return True
    if f"/projects/{uuid_l}" in url_l:
        return True
    return f"{uuid_l}.lovableproject.com" in url_l


def _cache_entry_has_strong_activity(raw: bytes, *, uuid: str) -> bool:
    """True when *this* UUID shows chat/edit/project-page traffic, not idle heat.

    Markers (including ``/projects/<uuid>``) are bound to URLs that reference the
    UUID. A sibling UUID's ``/chat`` (or prompt/tiba) — or stray ``/projects/<uuid>``
    text elsewhere in the same blob — must not promote an ambient host refresh to
    authorship-looking title + map nudge (GH-448).
    """
    uuid_l = (uuid or "").strip().lower()
    if not uuid_l:
        return False
    project_path = f"/projects/{uuid_l}".encode("ascii")
    urls = _filter_lovable_storage_urls(
        _extract_lovable_urls(raw),
        lovable_noise_profile="balanced",
    )
    for url in urls:
        if not _cache_url_belongs_to_uuid(url, uuid_l):
            continue
        url_bytes = (
            _canonicalize_lovable_storage_url(_trim_lovable_url_blob_suffix(url))
            .lower()
            .encode("utf-8", "ignore")
        )
        # Project workspace path is strong only on a URL owned by this UUID.
        if project_path in url_bytes:
            return True
        if any(marker in url_bytes for marker in _CACHE_STRONG_ACTIVITY_MARKERS):
            return True
    return False


def _cache_evidence_is_strong(
    raw: bytes,
    *,
    uuid: str,
    project: str,
    tiba_titles: dict[str, str],
) -> bool:
    """Config-mapped, same-entry tiba title, or chat/edit/project-page markers."""
    if str(project or "").strip() and str(project).strip() != "Uncategorized":
        return True
    if uuid in (tiba_titles or {}):
        return True
    return _cache_entry_has_strong_activity(raw, uuid=uuid)


def collect_lovable_cache_events(
    profiles,
    dt_from,
    dt_to,
    home: Path,
    classify_project: Callable,
    make_event: Callable,
    *,
    collapse_minutes: int = 15,
    title_map: dict[str, str] | None = None,
    raw_cache: dict | None = None,
) -> list:
    """Emit one event per cache file mtime burst that references a project UUID.

    ``raw_cache``, when given, is checked before reading a file from disk (and
    populated as a side effect) — shared with ``load_lovable_project_titles``
    so a file already read for the title map is not read again here.
    """
    titles = (
        title_map if title_map is not None else load_lovable_project_titles(home, raw_cache=raw_cache)
    )
    results: list = []
    scanned_bytes = 0
    for cache_dir in lovable_cache_dirs(home):
        for name, stat in sorted(_cache_files(cache_dir), key=lambda item: item[0]):
            size = stat.st_size
            if size > _CACHE_MAX_FILE_BYTES:
                continue
            ts = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
            if not (dt_from <= ts <= dt_to):
                continue
            path = cache_dir / name
            if scanned_bytes + size > _CACHE_MAX_SCAN_BYTES:
                break
            scanned_bytes += size
            if raw_cache is not None and path in raw_cache:
                raw = raw_cache[path]
            else:
                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                if raw_cache is not None:
                    raw_cache[path] = raw
            tiba_titles = _tiba_titles_from_bytes(raw)
            for uuid in _project_uuids_from_cache_activity(raw, tiba_titles=tiba_titles):
                canonical = _synthetic_lovable_project_url(uuid)
                # Classify without catalog title first so ambient unmapped rows do not
                # inherit stale projects/search names as "strong" evidence.
                project = classify_project(canonical, profiles)
                strong = _cache_evidence_is_strong(
                    raw, uuid=uuid, project=project, tiba_titles=tiba_titles
                )
                if strong:
                    display_title = titles.get(uuid) or tiba_titles.get(uuid, "")
                    if display_title:
                        project = classify_project(f"{canonical} {display_title}", profiles)
                    detail = _format_lovable_event_detail(
                        project, canonical, display_title=display_title
                    )
                else:
                    # Presence-only: keep the row for coverage honesty, but do not
                    # invite mapping of ambient/stale UUIDs (GH-448).
                    detail = _format_lovable_event_detail(
                        project,
                        canonical,
                        display_title="",
                        allow_map_nudge=False,
                    )
                results.append(make_event(SOURCE_NAME, ts, detail, project))
    merge_seconds = max(60, int(collapse_minutes or 15) * 60)
    return _merge_storage_events(results, merge_seconds=merge_seconds)
