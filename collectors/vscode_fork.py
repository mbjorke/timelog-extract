"""Shared log collector for VS Code-fork IDEs (Antigravity, Devin Desktop, ...).

These IDEs share the VS Code layout: an application-support directory with
``User/workspaceStorage/<id>/workspace.json`` folder mappings and a timestamped
``logs/`` tree whose lines look like ``2026-05-28 01:33:34.938 [info] ...``.

Each fork supplies its own base dir(s), source name, noise markers, and the set
of its own internal data dirs to ignore; this module owns the parsing, the
time-window filter, workspace→project attribution, and event construction.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence
from urllib.parse import unquote, urlparse

from core.repo_slug import path_attribution_anchor, workspace_root_for, workspace_roots

logger = logging.getLogger(__name__)

_TS_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_TS_ISO_BRACKET_PATTERN = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)(Z|[+-]\d{2}:\d{2})?\]"
)
_WORKSPACE_ID_PATTERN = re.compile(r"workspaceStorage/([^/\s\"']+)")
# macOS-specific: these forks store log data under ~/Library/Application Support,
# so workspace paths in the logs are always absolute /Users/... paths.
_WORKSPACE_PATH_PATTERN = re.compile(r"(/Users/[^\"'\s]+)")

# Tool/agent metadata trees under a real workspace — indexing them is IDE
# plumbing (skills/agents/hooks), not user editing. Descendants match
# ``{marker}/``; exact leaf matches ``endswith(marker)`` so a path like
# ``…/.vscode-test`` is not treated as ``…/.vscode``.
_IDE_METADATA_PATH_MARKERS = (
    "/.cursor",
    "/.claude",
    "/.vscode",
    "/.agents",
    "/.github/agents",
    "/.github/skills",
    "/.copilot",
)

# Log basenames that are pure IDE plumbing (never editing evidence). Matched
# case-insensitively against ``Path.name``.
_SKIP_LOG_BASENAMES = frozenset(
    {
        "customizationsdebug.log",  # agent/skill discovery floods (stock Code)
        "python language server.log",  # Pylance FG/IDX heartbeats
        "filewatcher.log",
    }
)

#: Terminals that come back and their sandbox check, when an editor's extension host restarts.
RESTART_NOISE = ("expanding terminal instance", "probing sandbox support")

# Operational noise common to every fork, filtered at every noise profile.
SHARED_BASE_NOISE = (
    "error getting submodules",
    "[error] enoent",
    "[error] enotempty",
    "file not found - git:/",
    "[git][revparse] unable to read file",
    "[git][gethead] failed",
    # Extension lifecycle / IDE plumbing — fires on window open and background
    # updates, never user work intent.
    "installing extension",
    "extension is already requested to install",
    "started downloading extension",
    "extracted extension to",
    "extension installed successfully",
    "uninstalling extension",
    "deleted marked for removal extension",
    "using tsserver from",
    "using askpass script",
    # Config-path polling ("User config path:", "Claude user config path:").
    "user config path:",
    "canvas sdk mirror",
    # The extension host starts again by itself, about every 50 minutes, day and night.
    *RESTART_NOISE,
    # FSEvents / parcel watcher drops — not editing evidence.
    "file watcher",
    # Agent/skill customization discovery (customizationsDebug / hooks).
    "[local]",
    "  root:",
)


_FORK_SOURCES = frozenset({"Antigravity", "Devin Desktop", "VS Code"})


def read_ide_version(base_dir: Path) -> Optional[str]:
    """Read the installed IDE version from ``<base_dir>/product.json``.

    Returns ``None`` when the file is missing, unreadable, or has no version field.
    """
    product_json = base_dir / "product.json"
    try:
        data = json.loads(product_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("Could not read IDE version from %s: %s", product_json, exc)
        return None
    version = data.get("version")
    if version is None:
        logger.debug("No version field in %s", product_json)
        return None
    text = str(version).strip()
    return text or None


def enrich_ide_collector_versions(
    collector_status: Dict[str, Dict[str, object]],
    home: Path,
) -> None:
    """Attach local install version metadata to IDE collector_status entries."""
    from collectors.antigravity import antigravity_base_dir
    from collectors.cursor import cursor_base_dir
    from collectors.vscode import vscode_base_dirs
    from collectors.windsurf import windsurf_base_dirs

    ide_base_dirs = {
        "Cursor": [cursor_base_dir(home)],
        "Devin Desktop": windsurf_base_dirs(home),
        "VS Code": vscode_base_dirs(home),
        "Antigravity": [antigravity_base_dir(home)],
    }
    for name, base_dirs in ide_base_dirs.items():
        status = collector_status.get(name)
        if status is None:
            continue
        for base_dir in base_dirs:
            version = read_ide_version(base_dir)
            if version:
                status["version"] = version
                break


def parse_fork_log_ts(line: str, local_tz):
    """Parse a leading VS Code-fork log timestamp; default naive ISO to local_tz.

    Handles both ``2026-05-28 01:33:34`` (assumed local) and bracketed ISO
    ``[2026-05-28T01:33:34(.fff)(±hh:mm|Z)]``. A bracket timestamp without an
    offset parses naive, so it is pinned to ``local_tz`` to keep the tz-aware
    window comparison from raising ``TypeError``.
    """
    m = _TS_PATTERN.match(line)
    if m:
        try:
            # fromisoformat accepts space separators and is ~30x faster than strptime.
            return datetime.fromisoformat(m.group(1)).replace(tzinfo=local_tz)
        except ValueError:
            return None
    m = _TS_ISO_BRACKET_PATTERN.match(line)
    if m:
        iso = (m.group(1) + (m.group(2) or "")).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=local_tz)
        return parsed
    return None


def _is_gittan_sync_artifact(text: str) -> bool:
    """True for local Gittan sync/diagnostic artifact lines (never user work)."""
    if ".gittan" in text and ("timelog_projects.json" in text or "decisions-" in text):
        return any(m in text for m in ("upload", "sync", "error", "enoent", "failed"))
    return False


_LOG_LINE = re.compile(r" — \[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")


def is_saved_log_noise(source: str, detail: str) -> bool:
    """A log line an older Gittan saved as work, which today's rules leave out.

    Only details made of a log line (``folder — 2026-08-27 06:30:17 …``): a chat may
    well be called "File watcher". The mildest profile decides, as for a live line.
    """
    match = _LOG_LINE.search(detail)
    if not match:
        return False
    # The folder's name is not part of the log line, and may hold any words.
    line = detail[match.start() + len(" — "):]
    if source == "Cursor":
        from collectors.cursor import _is_cursor_diagnostic_noise

        return _is_cursor_diagnostic_noise(line, noise_profile="lenient")
    if source in _FORK_SOURCES:
        return any(marker in line.lower() for marker in SHARED_BASE_NOISE)
    return False


def make_noise_filter(*, base_extra=(), strict=(), ultra_strict=()):
    """Build a noise predicate from marker tiers keyed by noise profile.

    ``lenient`` filters only the shared base (plus ``base_extra`` and Gittan
    artifacts); ``strict`` adds ``strict``; ``ultra-strict`` adds
    ``ultra_strict`` too.
    """
    base = SHARED_BASE_NOISE + tuple(base_extra)
    strict = tuple(strict)
    ultra_strict = tuple(ultra_strict)

    def _is_noise(line: str, noise_profile: str = "strict") -> bool:
        text = (line or "").lower()
        profile = (noise_profile or "strict").strip().lower()
        markers = list(base)
        if profile in {"strict", "ultra-strict"}:
            markers.extend(strict)
        if profile == "ultra-strict":
            markers.extend(ultra_strict)
        if any(marker in text for marker in markers):
            return True
        return _is_gittan_sync_artifact(text)

    return _is_noise


def load_fork_workspaces(base_dir: Path) -> dict:
    """Map workspaceStorage ids to folder paths for one fork base dir (URIs decoded)."""
    storage_dir = base_dir / "User" / "workspaceStorage"
    workspace_map: dict = {}
    if not storage_dir.exists():
        return workspace_map
    for workspace_json in storage_dir.glob("*/workspace.json"):
        workspace_id = workspace_json.parent.name
        try:
            data = json.loads(workspace_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        raw_uri = data.get("folder") or data.get("workspace")
        if not raw_uri:
            continue
        parsed = urlparse(raw_uri)
        path = unquote(parsed.path) if parsed.scheme == "file" else raw_uri
        workspace_map[workspace_id] = path
    return workspace_map


def collect_fork_logs(
    profiles,
    dt_from,
    dt_to,
    home,
    local_tz,
    classify_project,
    make_event,
    *,
    source_name: str,
    base_dirs: Sequence[Path],
    noise_fn: Callable[[str, str], bool],
    internal_paths: Sequence[str],
    noise_profile: str = "strict",
):
    """Scrape one or more VS Code-fork log trees into project-attributed events.

    Each timestamped, non-noise log line in the ``dt_from``..``dt_to`` window is
    attributed to a project via its workspace folder path — the mapped
    workspaceStorage id when present, else a ``/Users/...`` path that is not one
    of the IDE's own ``internal_paths``.
    """
    internals = tuple(p for p in internal_paths if p)
    # Hidden files/dirs directly under home (~/.zshrc, ~/.codeium, ~/.gittan, …)
    # are shell config, tool caches, or agent stores — never project work.
    home_dot_prefix = str(home).rstrip("/") + "/."

    def _is_internal(path: str) -> bool:
        if not path:
            return False
        if path.startswith(home_dot_prefix):
            return True
        # Truncated "…/Library/Application Support/…" (space stops the extractor).
        if path.rstrip("/").endswith("/Library/Application"):
            return True
        norm = path.rstrip("/")
        if any(
            f"{marker}/" in path or norm.endswith(marker)
            for marker in _IDE_METADATA_PATH_MARKERS
        ):
            return True
        return any(path.startswith(marker) for marker in internals)

    def _line_mentions_internal(line: str) -> bool:
        # Full markers (incl. spaces in "Application Support") must be checked
        # on the raw line — /Users/... extraction stops at whitespace and would
        # otherwise attribute a truncated "/Users/.../Library/Application".
        return any(marker in line for marker in internals)

    results = []
    for base_dir in base_dirs:
        logs_dir = base_dir / "logs"
        if not logs_dir.exists():
            continue
        workspace_map = load_fork_workspaces(base_dir)
        # Only folders the user actually opened can vouch for a scraped path.
        known_roots = workspace_roots(workspace_map.values())
        for log_file in logs_dir.glob("**/*.log"):
            if log_file.name.lower() in _SKIP_LOG_BASENAMES:
                continue
            try:
                with open(log_file, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        ts = parse_fork_log_ts(line, local_tz)
                        if not ts or not (dt_from <= ts <= dt_to):
                            continue
                        if noise_fn(line, noise_profile):
                            continue
                        workspace_path = None
                        m_id = _WORKSPACE_ID_PATTERN.search(line)
                        if m_id and workspace_map:
                            workspace_path = workspace_map.get(m_id.group(1))
                        if not workspace_path:
                            if _line_mentions_internal(line):
                                continue
                            m_path = _WORKSPACE_PATH_PATTERN.search(line)
                            if m_path and not _is_internal(m_path.group(1)):
                                # A path in a log line is not a workspace unless an
                                # opened workspace vouches for it (GH-529).
                                workspace_path = workspace_root_for(
                                    m_path.group(1), known_roots
                                )
                        if not workspace_path or _is_internal(workspace_path):
                            continue
                        project = classify_project(f"{workspace_path} {line}", profiles)
                        leaf = Path(workspace_path).name
                        detail = f"{leaf} — {line.strip()[:90]}"
                        results.append(
                            make_event(
                                source_name, ts, detail, project,
                                # Prefer the worktree-invariant repo slug over the dir leaf.
                                anchors=path_attribution_anchor(workspace_path),
                            )
                        )
            except OSError:
                continue
    return results
