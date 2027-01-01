"""Durable append-only JSONL evidence store (the shadow log).

Slice 2 / item 3 of ``docs/specs/local-evidence-shadow-log.md``. Captures
observed evidence into ``~/.gittan/evidence/events/YYYY-MM.jsonl`` so it survives
upstream source-log rotation, cache resets, and vendor retention limits.

Properties:

- **On by default, local only** — kept once Gittan has a projects config; ``"shadow_log": "off"``
  there turns it off, and ``gittan evidence --erase`` deletes what is kept.
- **Append-only**, one ``EvidenceRecord`` JSON per line.
- **Idempotent** — dedup on fingerprint across already-stored records, so
  re-running a report never double-writes.
- **Tamper-evident** — per-month hash chain (each record's ``prev_hash`` equals
  the previous record's ``content_hash``).
- **No background daemon** — capture runs only when a report/status command does.

The JSONL engine was chosen by the measured volume spike (GH-151): real volume
is ~30 records/day, so a swap to SQLite/DuckDB is unnecessary and, thanks to the
engine-agnostic record contract, would be migration-free if ever needed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.config import gittan_data_dir
from core.evidence_record import (
    compute_content_hash,
    compute_evidence_fingerprint,
    evidence_record_from_event,
)
from core.local_time import LOCAL_TZ
from core.sources import (
    GIT_COMMITS_SOURCE,
    OPEN_CHAT_SOURCES,
    OWN_HISTORY_SOURCES,
    WEB_PAGE_SOURCES,
    canonical_source_name,
)

_LOGGER = logging.getLogger(__name__)


def evidence_base_dir(home: Optional[Path] = None) -> Path:
    """Durable store root: ``~/.gittan/evidence`` (local, never uploaded).

    Resolved by :func:`core.config.gittan_data_dir`, so ``$GITTAN_HOME`` moves
    this store together with every other one (GH-549).
    """
    return gittan_data_dir(home) / "evidence"


def events_dir(base_dir: Path) -> Path:
    return base_dir / "events"


def spool_dir(home: Optional[Path] = None) -> Path:
    return gittan_data_dir(home) / "spool"


def spool_dir_for_base(base: Path) -> Path:
    """Spool belonging to the same store root as *base*.

    The spool is always a sibling of the evidence directory, under every
    resolution mode (explicit ``home``, ``$GITTAN_HOME``, canonical default).
    Deriving it from ``base`` rather than from the ambient home keeps read,
    write and delete on one root — see ``capture_events``, where a caller may
    pass ``base_dir`` without ``home``.
    """
    return Path(base).parent / "spool"


def _month_key(observed_at_iso: str) -> str:
    # observed_at is a normalized UTC ISO string; first 7 chars are YYYY-MM.
    return (observed_at_iso or "")[:7] or "unknown"


def _device_slug(device: Any) -> str:
    """Filename-safe device label, or "" when the record carries no device.

    Stem is human-readable; a 16-hex digest of the stripped label keeps file
    keys distinct when labels differ only by case, punctuation, or past the
    stem truncation — so two devices never share one monthly evidence file.
    """
    raw = str(device or "").strip()
    if not raw:
        return ""
    stem = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:24] or "device"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{stem}-{digest}"


def _record_file_key(record: Dict[str, Any]) -> str:
    """Return the stem of the file a record belongs in.

    Evidence is filed by month **and by the device that observed it**, so two
    devices sharing one data repo never write the same file — a git sync then
    has nothing to merge, and each file keeps its own valid hash chain. Records
    without a device keep the original ``YYYY-MM`` name (pre-device stores and
    single-device users are untouched).
    """
    month = _month_key(record.get("observed_at", ""))
    provenance = record.get("source_provenance") or {}
    device = _device_slug(provenance.get("device") if isinstance(provenance, dict) else "")
    return f"{month}.{device}" if device else month


def _month_path(events_directory: Path, month: str) -> Path:
    return events_directory / f"{month}.jsonl"


def load_store_state(events_directory: Path) -> Tuple[set, Dict[str, str]]:
    """Return ``(known_fingerprints, last_content_hash_by_month)``.

    Used for idempotent dedup and to continue each month's hash chain. Missing
    store or unreadable/garbled lines degrade gracefully (skipped, never raise).

    Fingerprints include both the stored value and a *canonical-source* recompute
    so rename aliases (e.g. Windsurf → Devin Desktop) collide for capture dedup.
    """
    fingerprints: set = set()
    last_hash: Dict[str, str] = {}
    if not events_directory.is_dir():
        return fingerprints, last_hash
    for path in sorted(events_directory.glob("*.jsonl")):
        last: Optional[str] = None
        try:
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    fp = rec.get("fingerprint")
                    if fp:
                        fingerprints.add(fp)
                    # Alias-aware key so a later capture under the canonical
                    # label is treated as the same observation.
                    canon_fp = compute_evidence_fingerprint(
                        canonical_source_name(rec.get("source")),
                        rec.get("observed_at"),
                        rec.get("detail"),
                    )
                    if canon_fp:
                        fingerprints.add(canon_fp)
                    if rec.get("content_hash"):
                        last = rec["content_hash"]
        except OSError:
            continue
        if last is not None:
            last_hash[path.stem] = last
    return fingerprints, last_hash


def capture_events(
    events: Iterable[Dict[str, Any]],
    *,
    base_dir: Optional[Path] = None,
    home: Optional[Path] = None,
    captured_at: Optional[Any] = None,
) -> Dict[str, Any]:
    """Append new (by fingerprint) events to the monthly JSONL store.

    Idempotent and append-only. The store directory is created only when there
    is something new to write, so a no-op run leaves the filesystem untouched.
    """
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    ev_dir = events_dir(base)
    captured = captured_at if captured_at is not None else datetime.now(timezone.utc)

    fingerprints, last_hash = load_store_state(ev_dir)

    all_events = list(events)
    # Read spool events from the store we are writing to. spool_dir(home)
    # resolves from the ambient home, which is wrong whenever a caller passes
    # base_dir without home: the real user's pending commit events would be
    # drained into an isolated store and then deleted, destroyed along with the
    # temporary directory. Both paths agree when base_dir is omitted, since the
    # spool is always a sibling of the evidence dir.
    sp_dir = spool_dir_for_base(base)
    spooled_events = []
    drained_files = []
    if sp_dir.is_dir():
        for path in sorted(sp_dir.glob("*.json")):
            try:
                with path.open(encoding="utf-8") as fh:
                    ev = json.load(fh)
                if not isinstance(ev, dict):
                    # json.load() happily returns [], null or a bare number.
                    # Those parse but are not events, and the old branch neither
                    # drained nor removed them — so every later capture rescanned
                    # the same file forever. Same disposal path as a decode error.
                    raise ValueError(f"expected a JSON object, got {type(ev).__name__}")
                spooled_events.append(ev)
                drained_files.append(path)
            except Exception as exc:
                _LOGGER.warning("Failed to read spool file %s: %s", path, exc)
                try:
                    path.unlink()
                except Exception:
                    pass

    all_events.extend(spooled_events)

    # Build records, then order by observed time so the hash chain is
    # deterministic regardless of collector iteration order.
    records = [evidence_record_from_event(ev, captured_at=captured) for ev in all_events]
    records.sort(key=lambda r: (r.get("observed_at", ""), r.get("fingerprint", "")))

    appended = 0
    skipped = 0
    seen_this_run: set = set()
    by_month_lines: Dict[str, List[str]] = {}
    for rec in records:
        fp = rec.get("fingerprint")
        canon_fp = compute_evidence_fingerprint(
            canonical_source_name(rec.get("source")),
            rec.get("observed_at"),
            rec.get("detail"),
        )
        if (
            not fp
            or fp in fingerprints
            or fp in seen_this_run
            or canon_fp in fingerprints
            or canon_fp in seen_this_run
        ):
            skipped += 1
            continue
        month = _record_file_key(rec)
        # content_hash excludes prev_hash, so chaining it in after the fact keeps
        # both the fingerprint and content_hash stable and valid.
        rec["prev_hash"] = last_hash.get(month)
        last_hash[month] = rec["content_hash"]
        seen_this_run.add(fp)
        seen_this_run.add(canon_fp)
        fingerprints.add(fp)
        fingerprints.add(canon_fp)
        by_month_lines.setdefault(month, []).append(
            json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        )
        appended += 1

    if appended:
        ev_dir.mkdir(parents=True, exist_ok=True)
        for month, lines in by_month_lines.items():
            with _month_path(ev_dir, month).open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")

    # Only delete successfully processed spool files once everything is done and no exceptions were raised
    if drained_files:
        for path in drained_files:
            try:
                path.unlink()
            except Exception as exc:
                _LOGGER.warning("Failed to delete spool file %s: %s", path, exc)

    return {
        "enabled": True,
        "base_dir": str(base),
        "appended": appended,
        "skipped": skipped,
        "months": sorted(by_month_lines.keys()),
    }


def shadow_log_config_setting(config_path: Any) -> str:
    """Read the persistent ``"shadow_log"`` key from the projects config.

    A durability feature must not depend on a per-run flag (GH-274: the store sat
    empty for months because no run ever passed ``--shadow-log on``), nor on a
    person finding a JSON key: a config without the key keeps the log. Any value
    other than "on", malformed JSON, or no config yet reads as "off".
    """
    if not config_path or not Path(config_path).expanduser().is_file():
        return "off"
    try:
        from core.config import load_projects_config_payload

        payload = load_projects_config_payload(Path(config_path).expanduser())
    except (OSError, ValueError):
        return "off"
    return "on" if str(payload.get("shadow_log", "on")).strip().lower() == "on" else "off"


def resolve_shadow_log(shadow_log: Any, config_path: Any = None) -> str:
    """Resolve the effective shadow-log state: CLI flag > config > default on.

    An explicit "on"/"off" from the CLI always wins (so ``--shadow-log off`` can
    suppress a config-enabled capture for one run). Anything else — the "auto"
    default, None, empty — defers to :func:`shadow_log_config_setting`.
    """
    explicit = str(shadow_log or "").strip().lower()
    if explicit in ("on", "off"):
        return explicit
    return shadow_log_config_setting(config_path)


def capture_if_enabled(
    shadow_log: Any,
    events: Iterable[Dict[str, Any]],
    *,
    home: Optional[Path] = None,
    config_path: Any = None,
) -> Optional[Dict[str, Any]]:
    """Capture when the resolved state is "on"; never raises into the report."""
    if resolve_shadow_log(shadow_log, config_path) != "on":
        return None
    try:
        return capture_events(events, home=home)
    except Exception as exc:  # capture must never break the report
        _LOGGER.warning("Shadow log capture failed: %s", exc)
        return {"enabled": True, "error": str(exc)}


def _read_month_records(path: Path) -> List[Dict[str, Any]]:
    """Parse one monthly JSONL file; garbled lines are skipped."""
    records: List[Dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    return records


def read_records(events_directory: Path) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """Yield ``(month, record)`` for all stored records, in file + line order."""
    if not events_directory.is_dir():
        return
    for path in sorted(events_directory.glob("*.jsonl")):
        for rec in _read_month_records(path):
            yield path.stem, rec


def kept_since(base_dir: Path) -> Optional[date]:
    """The day the store first captured anything, or None when it is empty."""
    days = [str(rec.get("captured_at") or "")[:10] for _, rec in read_records(events_dir(base_dir)) if isinstance(rec, dict)]
    try:
        return date.fromisoformat(min(day for day in days if day))
    except ValueError:  # empty store, or a stamp nobody can read
        return None


def _chain_breaks(by_month: Dict[str, List[Dict[str, Any]]]) -> List[str]:
    """Return human-readable descriptions of any hash-chain integrity failures."""
    breaks: List[str] = []
    for month in sorted(by_month):
        prev: Optional[str] = None
        for idx, rec in enumerate(by_month[month]):
            if rec.get("prev_hash") != prev:
                breaks.append(f"{month}[{idx}]: prev_hash does not match previous record")
            if rec.get("content_hash") != compute_content_hash(rec):
                breaks.append(f"{month}[{idx}]: content_hash mismatch (record altered)")
            prev = rec.get("content_hash")
    return breaks


def store_health(
    *,
    home: Optional[Path] = None,
    base_dir: Optional[Path] = None,
    today: Optional[str] = None,
) -> Dict[str, Any]:
    """Read-only health snapshot of the durable evidence store.

    Reports enabled state, totals, today's captures, last capture time, retention
    span, per-source counts, and tamper-evident chain integrity. Never writes.
    """
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    ev_dir = events_dir(base)
    if not ev_dir.is_dir():
        return {"enabled": False, "base_dir": str(base)}

    today_str = today or datetime.now(timezone.utc).date().isoformat()
    by_month: Dict[str, List[Dict[str, Any]]] = {}
    per_source: Dict[str, int] = {}
    per_device: Dict[str, Dict[str, Any]] = {}
    total = 0
    captured_today = 0
    last_captured: Optional[str] = None
    for month, rec in read_records(ev_dir):
        by_month.setdefault(month, []).append(rec)
        per_source[rec.get("source", "")] = per_source.get(rec.get("source", ""), 0) + 1
        provenance = rec.get("source_provenance") or {}
        device = str(provenance.get("device") or "").strip() if isinstance(provenance, dict) else ""
        if device:
            seen = per_device.setdefault(device, {"records": 0, "last_observed_at": None})
            seen["records"] += 1
            observed = str(rec.get("observed_at", "") or "")
            if observed and (seen["last_observed_at"] is None or observed > seen["last_observed_at"]):
                seen["last_observed_at"] = observed
        total += 1
        cap = str(rec.get("captured_at", "") or "")
        if cap and (last_captured is None or cap > last_captured):
            last_captured = cap
        if cap[:10] == today_str:
            captured_today += 1

    breaks = _chain_breaks(by_month)
    months = sorted(by_month)
    return {
        "enabled": True,
        "base_dir": str(base),
        "total_records": total,
        "records_captured_today": captured_today,
        "last_captured_at": last_captured,
        "months": months,
        "retention_span": f"{months[0]}..{months[-1]}" if months else None,
        "per_source": dict(sorted(per_source.items())),
        "per_device": dict(sorted(per_device.items())),
        "chain_ok": not breaks,
        "chain_breaks": breaks,
    }


def _moment(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _on_the_right_clock(rec: Dict[str, Any]) -> Optional[str]:
    """The fingerprint a record would have if its source has no time zone and an older Gittan read it.

    Lines without a zone (a worklog, some app logs) were once read with the offset of
    the day the report was made: summer work saved in winter is an hour late. The
    source, or a later record, then shows the same line at its real time. ``None``
    when both days had the same offset, and for chats: their times have a zone, and two
    prompts an hour apart have the same text, the chat's name. The record alone cannot tell if it is late.
    """
    observed, captured = _moment(rec.get("observed_at")), _moment(rec.get("captured_at"))
    if observed is None or captured is None or rec.get("source") in OPEN_CHAT_SOURCES:
        return None
    read_with = captured.astimezone(LOCAL_TZ).utcoffset() or timedelta(0)
    own = observed.astimezone(LOCAL_TZ).utcoffset() or timedelta(0)
    if read_with == own:
        return None
    return compute_evidence_fingerprint(
        canonical_source_name(rec.get("source")), observed + read_with - own, rec.get("detail")
    )


def replay_into_events(
    live_events: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    *,
    home: Optional[Path] = None,
    base_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Merge stored evidence into ``live_events`` for the window ``[dt_from, dt_to]``.

    Stored records whose fingerprint is not already present live are converted
    back to event dicts (marked ``replayed``) and appended — restoring evidence
    whose upstream source has since rotated. Returns ``(events, restored_count)``.
    """
    from collectors.vscode_fork import is_saved_log_noise

    base = base_dir if base_dir is not None else evidence_base_dir(home)
    ev_dir = events_dir(base)
    if not ev_dir.is_dir():
        return list(live_events), 0

    # Dedup against live events using *canonical* source names so a stored
    # legacy "Windsurf" record matches a live "Devin Desktop" observation
    # instead of being replayed as a duplicate (CodeRabbit on #423).
    live_fps = {
        compute_evidence_fingerprint(
            canonical_source_name(ev.get("source")),
            ev.get("timestamp"),
            ev.get("detail"),
        )
        for ev in live_events
    }
    # The data repo is the folder holding evidence/; ".gittan" also covers other devices' default.
    data_repo_names = frozenset(n for n in {".gittan", base.parent.name} if n)
    window_from = dt_from.astimezone(timezone.utc)
    window_to = dt_to.astimezone(timezone.utc)
    restored: List[Dict[str, Any]] = []
    records = [rec for _month, rec in read_records(ev_dir)]
    captured_last: Dict[str, str] = {}
    for rec in records:
        fp = compute_evidence_fingerprint(canonical_source_name(rec.get("source")), rec.get("observed_at"), rec.get("detail"))
        captured_last[fp] = max(captured_last.get(fp, ""), str(rec.get("captured_at") or ""))
    for rec in records:
        raw_source = rec.get("source", "")
        canon_source = canonical_source_name(raw_source)
        if canon_source in OWN_HISTORY_SOURCES or _is_gittan_data_commit(canon_source, rec, data_repo_names):
            continue
        if is_saved_log_noise(canon_source, str(rec.get("detail") or "")):
            continue
        stored_fp = rec.get("fingerprint")
        canon_fp = compute_evidence_fingerprint(
            canon_source, rec.get("observed_at"), rec.get("detail")
        )
        # Match either the stored fingerprint (same-label era) or a
        # canonical recompute (rename / alias).
        if (stored_fp and stored_fp in live_fps) or canon_fp in live_fps:
            continue
        try:
            obs_dt = datetime.fromisoformat(str(rec.get("observed_at")))
        except (TypeError, ValueError):
            continue
        if obs_dt.tzinfo is None:
            obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        if not (window_from <= obs_dt <= window_to):
            continue
        real_fp = _on_the_right_clock(rec)
        if real_fp and (real_fp in live_fps or captured_last.get(real_fp, "") > str(rec.get("captured_at") or "")):
            continue
        live_fps.add(canon_fp)
        if stored_fp:
            live_fps.add(stored_fp)
        restored.append(
            {
                "source": canon_source,
                "timestamp": obs_dt,
                "detail": rec.get("detail", ""),
                "project": rec.get("project_at_capture", ""),
                "source_provenance": rec.get("source_provenance"),
                "replayed": True,
            }
        )
        if rec.get("teams_kind"):
            restored[-1]["teams_kind"] = rec["teams_kind"]
        # Older records do not say whether the page was mail or a calendar, so assume it was.
        if canon_source in WEB_PAGE_SOURCES and rec.get("private_title") is not False:
            restored[-1]["private_title"] = True
    return list(live_events) + restored, len(restored)


def _is_gittan_data_commit(canon_source: str, rec: Dict[str, Any], repo_names: frozenset[str]) -> bool:
    """A commit in Gittan's own data repo (``~/.gittan`` or ``$GITTAN_HOME``): evidence syncing itself, not work.

    The commit hook skips that repo now, but older hooks and other devices
    recorded its autocommits, dozens a day at all hours. Replaying them filled
    the week with 0.1 h "internal" blocks and glued real sessions together.
    The hook writes ``[<repo dir name>:<branch>] subject`` and the dir name as project.
    """
    if canon_source != GIT_COMMITS_SOURCE:
        return False
    detail = str(rec.get("detail") or "")
    project = str(rec.get("project_at_capture") or "")
    return any(
        project == name or detail.startswith(f"[{name}:") or detail.startswith(f"[{name}]") for name in repo_names
    )


def resolve_shadow_replay(shadow_replay: Any, config_path: Any = None) -> str:
    """``on``, ``off`` or ``auto``. ``auto`` stays only when the config keeps the log, which it does unless it says ``"shadow_log": "off"``."""
    value = str(shadow_replay or "off").strip().lower()
    if value == "auto":
        return "auto" if shadow_log_config_setting(config_path) == "on" else "off"
    return "on" if value == "on" else "off"


def _belongs_in_every_report(event: Dict[str, Any], collector_status: Dict[str, Dict[str, Any]]) -> bool:
    """What ``auto`` may restore: work a source on this computer once showed, and has since dropped.

    Not commits from the hook, which no live source shows: they include commits by
    cloud agents, and once turned a 1.6 h day into 9.8 h (#606). Not a source that
    is switched off for this report either; one that could not be read is not switched off.
    """
    source = event["source"]
    if source == GIT_COMMITS_SOURCE:
        return False
    if source == "Safari":
        status_key = "Safari"
    elif source in WEB_PAGE_SOURCES:
        status_key = "Chrome"
    else:
        status_key = source
    status = collector_status.get(status_key) or {}
    return bool(status.get("enabled", True) or status.get("failed"))


def _current_project(event: Dict[str, Any], profiles: List[Dict[str, Any]], classify: Any) -> str:
    """The project a restored event belongs to under today's rules.

    The log keeps the project name of that day, which may have been renamed since,
    or was only a folder's name. For web pages the title is all there is, and it
    follows the rules as they are now. Elsewhere the log knows more than its text
    (a folder, a branch), so a project that still exists is kept.
    """
    stored = str(event.get("project") or "")
    known = {profile["name"] for profile in profiles}
    detail = str(event.get("detail") or "")
    if stored in known and event["source"] not in WEB_PAGE_SOURCES:
        return stored
    if stored in known:
        return classify(detail, profiles) if classify(detail, profiles) in known else stored
    found = classify(f"{stored} {detail}", profiles)
    return found if found in known else stored


def maybe_replay(
    live_events: List[Dict[str, Any]],
    *,
    args: Any,
    dt_from: datetime,
    dt_to: datetime,
    home: Optional[Path] = None,
    base_dir: Optional[Path] = None,
    local_tz: Any = None,
    profiles: Optional[List[Dict[str, Any]]] = None,
    classify: Any = None,
    collector_status: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Restore stored evidence the live pass did not produce; records the count on ``args``.

    ``auto`` (the default) works when the config keeps the log, and leaves out
    what a plain report never showed. ``on`` restores everything stored,
    including commits by cloud agents and on other devices.

    Today is replayed too. Double counting is prevented by fingerprint, not by
    the calendar: a live event and its stored record share ``(source,
    timestamp, detail)`` and collapse to one.

    Never raises into the report.
    """
    setattr(args, "shadow_replay_restored", 0)
    mode = resolve_shadow_replay(getattr(args, "shadow_replay", "off"), getattr(args, "projects_config", None))
    if mode == "off":
        return live_events
    try:
        events, _count = replay_into_events(live_events, dt_from, dt_to, home=home, base_dir=base_dir)
        restored = events[len(live_events):]
        if mode == "auto":
            restored = [ev for ev in restored if _belongs_in_every_report(ev, collector_status or {})]
        if profiles and classify:
            restored = [{**ev, "project": _current_project(ev, profiles, classify)} for ev in restored]
        setattr(args, "shadow_replay_restored", len(restored))
        return [*live_events, *restored]
    except Exception as exc:  # replay must never break the report
        _LOGGER.warning("Shadow log replay failed: %s", exc)
        return live_events


def export_store(
    dest: Any, *, home: Optional[Path] = None, base_dir: Optional[Path] = None
) -> Dict[str, Any]:
    """Write all stored records to a single JSONL file (user data export)."""
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    records = [rec for _month, rec in read_records(events_dir(base))]
    dest_path = Path(dest).expanduser()
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records)
    dest_path.write_text(body + ("\n" if records else ""), encoding="utf-8")
    return {"records": len(records), "path": str(dest_path)}


def erase_store(*, home: Optional[Path] = None, base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Delete the entire local evidence store (user-owned data erase).

    The commits still waiting in the spool go too: the next capture would put
    them back in the store the person just erased.
    """
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    existing = [path for path in (base, spool_dir_for_base(base)) if path.exists()]
    for path in existing:
        shutil.rmtree(path)
    removed = bool(existing) and not any(path.exists() for path in existing)
    return {"removed": removed, "path": str(base)}


def repair_store(
    *, home: Optional[Path] = None, base_dir: Optional[Path] = None
) -> Dict[str, Any]:
    """Re-link hash chains and drop duplicate records, file by file.

    A git merge of two devices' evidence concatenates records, which breaks the
    order-dependent ``prev_hash`` chain even though every record is genuine.
    Repair is the cure for a store that already got merged that way: within each
    file it keeps the first record per fingerprint, orders by observed time, and
    re-links the chain. It never drops a unique observation and never merges
    files together.

    Prefer prevention: device-filed evidence (``YYYY-MM.<device>.jsonl``) gives
    git nothing to merge in the first place.
    """
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    ev_dir = events_dir(base)
    if not ev_dir.is_dir():
        return {"enabled": False, "files_repaired": 0, "duplicates_removed": 0}

    files_repaired = 0
    duplicates_removed = 0
    for path in sorted(ev_dir.glob("*.jsonl")):
        records = _read_month_records(path)
        if not records:
            continue
        seen: set = set()
        unique: List[Dict[str, Any]] = []
        for rec in records:
            fp = rec.get("fingerprint")
            canon_fp = compute_evidence_fingerprint(
                canonical_source_name(rec.get("source")),
                rec.get("observed_at"),
                rec.get("detail"),
            )
            keys = {k for k in (fp, canon_fp) if k}
            if keys and keys & seen:
                duplicates_removed += 1
                continue
            seen.update(keys)
            unique.append(rec)
        unique.sort(key=lambda r: (str(r.get("observed_at", "")), str(r.get("fingerprint", ""))))

        before = [rec.get("prev_hash") for rec in records]
        prev: Optional[str] = None
        for rec in unique:
            rec["prev_hash"] = prev
            prev = rec.get("content_hash")
        after = [rec.get("prev_hash") for rec in unique]
        if len(unique) != len(records) or before != after:
            path.write_text(
                "\n".join(
                    json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in unique
                )
                + "\n",
                encoding="utf-8",
            )
            files_repaired += 1

    return {
        "enabled": True,
        "files_repaired": files_repaired,
        "duplicates_removed": duplicates_removed,
        "base_dir": str(base),
    }


def prune_older_than(
    days: int,
    *,
    home: Optional[Path] = None,
    base_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Drop records older than ``days`` and re-link each month's hash chain.

    Retention/privacy control (not a storage need at observed volumes). Records
    with an unparseable ``observed_at`` are kept. Emptied month files are removed.
    """
    if days <= 0:
        raise ValueError("days must be positive")
    base = base_dir if base_dir is not None else evidence_base_dir(home)
    ev_dir = events_dir(base)
    if not ev_dir.is_dir():
        return {"enabled": False, "removed": 0, "kept": 0}
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    removed = 0
    kept = 0
    for path in sorted(ev_dir.glob("*.jsonl")):
        records = _read_month_records(path)
        survivors: List[Dict[str, Any]] = []
        for rec in records:
            try:
                obs = datetime.fromisoformat(str(rec.get("observed_at")))
            except (TypeError, ValueError):
                survivors.append(rec)
                continue
            if obs.tzinfo is None:
                obs = obs.replace(tzinfo=timezone.utc)
            if obs < cutoff:
                removed += 1
            else:
                survivors.append(rec)
        kept += len(survivors)
        if not survivors:
            path.unlink()
        elif len(survivors) != len(records):
            prev: Optional[str] = None
            for rec in survivors:
                rec["prev_hash"] = prev
                prev = rec.get("content_hash")
            path.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in survivors) + "\n",
                encoding="utf-8",
            )
    return {"enabled": True, "removed": removed, "kept": kept}
