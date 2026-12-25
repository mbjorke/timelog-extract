"""Sorting rules in plain words: why hours landed on a project, and changing that by chat.

A person should never have to read ``timelog_projects.json``. They say "those
hours were for another customer"; the assistant finds the rule, shows which
hours a change would move, and saves it when they agree.

The preview is a real report with the changed rules, compared with one without
them. Nothing here guesses what a rule would do.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

from core.config import (
    as_list,
    backup_projects_config_if_exists,
    load_projects_config_payload,
    normalize_profile,
    save_projects_config_payload,
)
from core.mcp_hours import TITLED_SOURCES, UNCATEGORIZED
from core.mcp_protocol import ToolError
from core.rule_explain import matching_rules
from core.tracked_url_policy import is_over_broad_tracked_url, is_shared_tool_name

try:
    import fcntl
except ImportError:  # Windows: only threads of one process are kept apart
    fcntl = None  # type: ignore[assignment]

_THREAD_LOCK = threading.Lock()
RULE_LOG = "rule-changes.jsonl"
MAX_CHANGES = 10
MAX_RULE = 200
MIN_WORD = 2
MAX_EXAMPLES = 5
WEB_SOURCES = {"Chrome", "WordPress", "Lovable (web)"}
_MAIL_PAGE = re.compile(r"\b(gmail|outlook|proton mail|yahoo mail|webmail|google calendar|google kalender)\b", re.IGNORECASE)
_FIELDS = {
    "add_words": ("match_terms", True),
    "remove_words": ("match_terms", False),
    "add_web_addresses": ("tracked_urls", True),
    "remove_web_addresses": ("tracked_urls", False),
}


def load_payload(path: Path) -> Dict[str, Any]:
    try:
        payload = load_projects_config_payload(path)
    except (OSError, ValueError) as exc:
        raise ToolError(f"Gittan could not read the rules: {exc}") from exc
    if not isinstance(payload.get("projects"), list):
        raise ToolError("the projects file has no list of projects")
    return payload


def fingerprint(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]


def profiles_of(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for raw in payload["projects"]:
        if isinstance(raw, dict) and raw.get("enabled", True):
            try:
                out.append(normalize_profile(raw))
            except ValueError:
                continue  # `gittan doctor` reports a broken project
    return out


# --- what is wrong with the rules ---------------------------------------------


def rule_problems(profiles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rules that are likely to give one customer another's hours."""
    problems: List[Dict[str, Any]] = []
    owners: Dict[Tuple[str, str], Dict[str, str]] = defaultdict(dict)
    for profile in profiles:
        name = profile["name"]
        for url in profile["tracked_urls"]:
            if is_over_broad_tracked_url(url):
                problems.append(
                    {
                        "problem": "too_broad",
                        "projects": [name],
                        "rule": url,
                        "why": f"Every page there counts as {name} unless its title names another project. "
                        "The address of one project, chat or document is safer.",
                    }
                )
            owners[("web address", _address(url))][name] = profile["customer"]
        for word in profile["match_terms"]:
            if is_shared_tool_name(word) and word != name.lower():
                problems.append(
                    {
                        "problem": "too_broad",
                        "projects": [name],
                        "rule": word,
                        "why": f"{word} is a tool, and its name is on every customer's pages there. "
                        f"All of them lean towards {name}.",
                    }
                )
            owners[("word", word)][name] = profile["customer"]
    for (kind, rule), names in sorted(owners.items()):
        if len({customer.casefold() for customer in names.values()}) > 1:
            problems.append(
                {
                    "problem": "on_two_customers",
                    "projects": sorted(names),
                    "rule": rule,
                    "why": f"The same {kind} belongs to more than one customer, so it cannot tell their work apart.",
                }
            )
    return problems


# --- why did it land there ----------------------------------------------------


def _event_rules(event: Dict[str, Any], profiles: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    if isinstance(event.get("rules"), list):
        return event["rules"]
    anchors = event.get("anchors") or {}
    return matching_rules(" ".join([str(event.get("detail") or ""), *map(str, anchors.values())]), profiles)


def explain(
    report: Dict[str, Any], project: str, profiles: List[Dict[str, Any]], *, with_titles: bool
) -> List[Dict[str, Any]]:
    """The traces behind a project's hours, grouped by the rules that put them there."""
    groups: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    for day, data in sorted((report.get("days") or {}).items()):
        for session in data.get("sessions") or []:
            for event in session.get("events") or []:
                if event.get("project") != project:
                    continue
                anchors = event.get("anchors") or {}
                rules = _event_rules(event, profiles)
                own = tuple((r["rule"], r["kind"]) for r in rules if r["project"] == project)
                others = tuple(sorted({r["project"] for r in rules if r["project"] != project}))
                answered = anchors.get("project_from") == "intent"
                group = groups.setdefault(
                    (event.get("source"), own, others, answered),
                    {"seen_in": event.get("source"), "traces": 0, "days": {}, "titles": {}},
                )
                group["traces"] += 1
                group["days"][day] = None
                title = _title(event)
                if title:
                    group["titles"][title] = None
    out = []
    for (_source, own, others, answered), group in sorted(groups.items(), key=lambda kv: -kv[1]["traces"]):
        entry: Dict[str, Any] = {
            "seen_in": group["seen_in"],
            "traces": group["traces"],
            "days": list(group["days"]),
            "because": _because(own, answered, project),
            "rules": [] if answered else [{"rule": rule, "kind": kind} for rule, kind in own],
        }
        if others:
            entry["also_fits"] = list(others)
        if with_titles and group["titles"]:
            entry["examples"] = list(group["titles"])[:MAX_EXAMPLES]
        out.append(entry)
    return out


def _title(event: Dict[str, Any]) -> str:
    """Chat and page titles. Never mail or calendar."""
    source = event.get("source")
    label = str((event.get("anchors") or {}).get("label") or "").strip()
    if source in TITLED_SOURCES:
        return label[:120]
    if source in WEB_SOURCES:
        page = str(event.get("detail") or "").strip()
        if event.get("private_title") or _MAIL_PAGE.search(f"{label} {page}"):
            return ""  # the title of such a page is somebody's subject line or meeting
        return "" if "://" in page else " | ".join(dict.fromkeys(p for p in (label, page) if p))[:120]
    return ""


def _because(own: Tuple[Tuple[str, str], ...], answered: bool, project: str) -> str:
    if answered:
        return "The person said so about this chat."
    if project == UNCATEGORIZED:
        return "No project's words or web addresses fit."
    kinds = {kind for _, kind in own}
    if "web_address" in kinds:
        return "The page is at one of the project's web addresses."
    if "word" in kinds:
        return "One of the project's words was in the title, folder or address."
    if "broad_web_address" in kinds:
        return "Only a web address shared by many customers fits, so this may be wrong."
    return "Matched on something Gittan does not keep, such as a full folder path, or saved under older rules."


# --- changing the rules -------------------------------------------------------


def _address(raw: str) -> str:
    """``https://www.Example.com/x/`` and ``example.com/x`` are the same rule."""
    text = str(raw).strip().lower()
    for prefix in ("https://", "http://", "www."):
        text = text.removeprefix(prefix)
    return text.rstrip("/")


def _clean(value: Any, field: str) -> str:
    text = " ".join(str(value).split()).lower() if isinstance(value, str) else ""
    if not text or len(text) > MAX_RULE:
        raise ToolError(f"{field}: every rule must be 1-{MAX_RULE} characters of text")
    if field == "add_words" and len(text) < MIN_WORD:
        raise ToolError(f"{text!r} is too short to be a word for a project; it would match by accident")
    if field.endswith("web_addresses"):
        text = _address(text)
        host = urlparse(f"//{text}").hostname or ""
        if " " in text or (field == "add_web_addresses" and "." not in host):
            raise ToolError(f"{value!r} is not a web address")
    return text


def apply_changes(payload: Dict[str, Any], changes: Any) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """``(changed payload, the changes that undo it)``. The payload passed in is left alone."""
    if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_CHANGES:
        raise ToolError(f"changes must be a list of 1-{MAX_CHANGES} objects")
    out = copy.deepcopy(payload)
    by_name = {
        str(p.get("name", "")).strip().casefold(): p
        for p in out["projects"]
        if isinstance(p, dict) and str(p.get("name", "")).strip()
    }
    for change in changes:
        if not isinstance(change, dict) or set(change) - {"project", *_FIELDS}:
            raise ToolError(f"a change has project and any of {', '.join(_FIELDS)}")
        raw = by_name.get(str(change.get("project") or "").strip().casefold())
        if raw is None:
            raise ToolError(
                f"{change.get('project')!r} is not a project", known_projects=sorted(p["name"] for p in by_name.values())
            )
        name = str(raw["name"]).strip()
        # Without a list of its own, a project matches on its name. Keep that when adding the first word.
        stored = {
            "match_terms": as_list(raw["match_terms"]) if "match_terms" in raw else [name.lower()],
            "tracked_urls": as_list(raw.get("tracked_urls")),
        }
        touched = set()
        for field, (key, adding) in _FIELDS.items():
            values = change.get(field) or []
            if not isinstance(values, list):
                raise ToolError(f"{field} must be a list")
            for value in values:
                rule = _clean(value, field)
                present = [t for t in stored[key] if _same(key, t) == rule]
                if adding and not present:
                    stored[key].append(rule)
                elif not adding:
                    if not present:
                        raise ToolError(f"{name} has no rule {rule!r}", rules_of_project=stored[key])
                    if key == "match_terms" and rule == name.lower():
                        raise ToolError(f"{name} always matches on its own name; that word cannot be removed")
                    stored[key] = [t for t in stored[key] if t not in present]
                touched.add(key)
        if not touched:
            raise ToolError(f"the change for {name} adds and removes nothing")
        for key in touched:
            raw[key] = stored[key]
        if not raw.get("match_terms", True) and not raw.get("tracked_urls"):
            raise ToolError(f"{name} would have no rules left, and Gittan would stop finding its time")
        try:
            normalize_profile(raw)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
    if out == payload:
        raise ToolError("the rules are already like that; there is nothing to change")
    return out, _reverse(payload, out)


def _same(key: str, rule: Any) -> str:
    return _address(rule) if key == "tracked_urls" else " ".join(str(rule).split()).lower()


def _reverse(before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The changes that lead from ``after`` back to ``before``, whatever order led there."""
    undo = []
    for old, new in zip(before["projects"], after["projects"]):
        if old == new:
            continue
        back: Dict[str, Any] = {"project": str(old["name"]).strip()}
        for key, what in (("match_terms", "words"), ("tracked_urls", "web_addresses")):
            if key not in new:
                continue
            was = as_list(old[key]) if key in old else ([back["project"].lower()] if key == "match_terms" else [])
            had, has = ({_same(key, rule) for rule in rules} for rules in (was, as_list(new[key])))
            if had - has:
                back[f"add_{what}"] = sorted(had - has)
            if has - had:
                back[f"remove_{what}"] = sorted(has - had)
        if len(back) > 1:  # the same rules in another order need no undoing
            undo.append(back)
    return undo


def reports_before_and_after(runner: Any, args: List[str], config: Path, changed: Dict[str, Any]) -> Tuple[Dict, Dict]:
    """The same report with today's rules and with the changed ones, read at the same time.

    ``args`` is the report command with ``--projects-config <config>``. The changed
    rules live in a file next to the real one, because paths in it are relative to
    its folder. It is named like a backup, which the data folder's sync leaves out.
    """
    fd, name = tempfile.mkstemp(dir=config.parent, prefix=f"{config.stem}.backup.preview-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(changed, handle, ensure_ascii=False)
        # A preview must not reach the evidence store: it would remember hours under rules nobody chose.
        after = [name if a == str(config) else a for a in args] + ["--shadow-log", "off"]
        with ThreadPoolExecutor(2) as pool:
            old, new = pool.map(lambda a: _run(runner, a), (args, after))
        return old, new
    finally:
        os.unlink(name)


def _run(runner: Any, args: List[str]) -> Dict[str, Any]:
    ok, output = runner(args)
    try:
        report = json.loads(output) if ok else None
    except ValueError:
        report = None
    if not isinstance(report, dict):
        raise ToolError(f"Gittan could not read the hours: {str(output)[:300]}")
    return report


def moved_traces(
    before: Dict[str, Any], after: Dict[str, Any], *, started: datetime
) -> Dict[Tuple[str, Optional[str], Optional[str]], List[str]]:
    """``(day, from, to) -> titles`` of the traces that change project.

    Web pages are only read when some rule fits them, so a change can also make
    traces appear (from ``None``) or drop out (to ``None``).
    """

    def index(report: Dict[str, Any]) -> Dict[Tuple[Any, ...], Tuple[str, str, str]]:
        found = {}
        for day, data in (report.get("days") or {}).items():
            for session in data.get("sessions") or []:
                for event in session.get("events") or []:
                    key = (event.get("source"), event.get("timestamp"), event.get("detail"))
                    found[key] = (day, str(event.get("project")), _title(event))
        return found

    def comes_and_goes(key: Tuple[Any, ...]) -> bool:
        """Work done while the reports ran, or GitHub not answering one of them, is not the rules' doing."""
        try:
            return key[0] == "GitHub" or datetime.fromisoformat(str(key[1]).replace("Z", "+00:00")) >= started
        except (TypeError, ValueError):
            return False

    old, new = index(before), index(after)
    out: Dict[Tuple[str, Optional[str], Optional[str]], List[str]] = defaultdict(list)
    for key in old.keys() | new.keys():
        day, _project, title = old.get(key) or new[key]
        source, target = (side[key][1] if key in side else None for side in (old, new))
        if source == target or (None in (source, target) and comes_and_goes(key)):
            continue
        out[(day, source, target)].append(title)
    return {key: sorted(out[key]) for key in sorted(out, key=lambda k: (k[0], k[1] or "", k[2] or ""))}


@contextmanager
def rules_lock(data_dir: Path) -> Iterator[None]:
    """Held from reading the rules to saving them, so two AI apps cannot undo each other's change."""
    with _THREAD_LOCK, (data_dir / ".rules.lock").open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield  # closing the file releases the lock


def save_changes(
    config: Path, before: Dict[str, Any], changed: Dict[str, Any], *, data_dir: Path, entry: Dict[str, Any]
) -> Optional[Path]:
    """Write the rules, with a backup first and a line in the log of what was answered.

    Both or neither: without the line, nobody could see who asked for the change or undo it.
    """
    line = json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}, ensure_ascii=False)
    fd = os.open(data_dir / RULE_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:  # opened first: it may not be writable
        backup = backup_projects_config_if_exists(config)
        save_projects_config_payload(config, changed)
        try:
            handle.write(line + "\n")
            handle.flush()
        except OSError:
            save_projects_config_payload(config, before)
            raise
    return backup
