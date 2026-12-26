from __future__ import annotations

import functools
import math
import re
from bisect import bisect_right
from datetime import timedelta
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse, urlunparse

from core.sources import (
    AGENT_SOURCES,
    ATTENDED_SOURCES,
    canonical_source_name,
    has_project,
    is_loose_chat,
    without_loose_chats,
)
from core.tracked_url_policy import is_over_broad_tracked_url

GENERIC_TOOL_TERMS = {
    "cloudflare",
    "jira",
    "jira.com",
    "atlassian",
    "toggl",
    "toggl.com",
    "toggle",
    "toggle.com",
}

# Impact types for pre-compiled profile index
_IMPACT_GENERIC = 0
_IMPACT_PATH = 1
_IMPACT_NORMAL = 2
_IMPACT_NAME = 3
#: A specific ``tracked_urls`` entry — one conversation, one page. This is the
#: "explicit binding" at the top of the documented matching ladder
#: (``docs/product/agent-context.md``), so it wins outright rather than being
#: added to a score. See ``classify_project``.
_IMPACT_URL = 4
#: A ``tracked_urls`` entry that would match unrelated work on a shared host
#: (a bare ``claude.ai``, ``supabase.com/dashboard``). It is a host hint, not a
#: binding to *this* page, so it never reaches the binding tier — otherwise one
#: over-broad entry would capture every page on that host and outrank every
#: other profile.
_IMPACT_URL_BROAD = 5

#: Score for such an entry. It still decides when nothing else matches, but one
#: ordinary term (1.0) for another project must win: a tab titled with one
#: customer's name is that customer's, whichever project listed the tool.
_BROAD_URL_WEIGHT = 0.5

#: Score for an issue key resolved only through its Jira project prefix. Below
#: an ordinary ``match_terms`` hit (1.0) on purpose: an inference must lose to
#: declared term evidence for another customer.
_ISSUE_PREFIX_WEIGHT = 0.5


@functools.lru_cache(maxsize=1024)
def _is_path_like_term(term: str) -> bool:
    t = (term or "").strip().lower()
    return "/" in t or "\\" in t or t.startswith("users/") or t.startswith("workspace/")


_URL_TOKEN_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

#: An issue key as ``core/config.py`` validates it for ``jira_issue_key``
#: (``ABC-123``, underscores allowed for instances that use them) — matched
#: case-insensitively here, because a branch name usually lowercases the key it
#: carries (``feature/gh-527-foo``) and a branch key is rank 3 of the ladder just
#: as much as the commit subject is.
#:
#: Deliberately a third pattern rather than an import: ``core/jira_sync.py``
#: reaches the network stack, and this runs on the hot classification path.
#: The three in-tree spellings disagree (jira_sync rejects underscores that
#: config accepts) — noted as a cleanup in the D3 section of
#: ``docs/specs/project-field-detection-signals.md``, not fixed here, because
#: widening jira_sync would change what gets *posted*.
_ISSUE_KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9_]+-\d+)\b")


@functools.lru_cache(maxsize=1024)
def _issue_keys_in(text: str) -> frozenset[str]:
    """Upper-cased issue keys appearing in ``text`` (original case, not the haystack).

    Runs on the raw text because the haystack is lower-cased before matching and
    a key is written in upper case wherever it is declared.
    """
    if "-" not in text:
        return frozenset()
    return frozenset(match.upper() for match in _ISSUE_KEY_RE.findall(text))


def _issue_key_prefix(key: str) -> str:
    """``ABC`` from ``ABC-123`` — the Jira project the issue belongs to."""
    head, _, _tail = str(key or "").rpartition("-")
    return head.strip().upper()


@functools.lru_cache(maxsize=2048)
def _normalize_lovable_url_token(url: str) -> str:
    raw = (url or "").strip().rstrip(".,;)")
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"}:
        return ""
    host = (parsed.netloc or "").lower().strip().rstrip(".")
    if not host:
        return ""
    if host.endswith(".lovableproject"):
        host = f"{host}.com"
    elif host == "lovableproject":
        host = "lovableproject.com"
    rebuilt = urlunparse(
        (parsed.scheme, host, parsed.path or "", parsed.params or "", parsed.query or "", parsed.fragment or "")
    )
    return rebuilt.lower()


@functools.lru_cache(maxsize=1024)
def _normalized_url_variants(text: str) -> str:
    if not text or "http" not in text:
        return ""
    variants = []
    for token in _URL_TOKEN_RE.findall(text):
        normalized = _normalize_lovable_url_token(token)
        if normalized:
            variants.append(normalized)
    return " ".join(variants)


@functools.lru_cache(maxsize=1024)
def _prepare_haystack_and_word_set(text_lower: str) -> tuple[str, frozenset[str]]:
    """Pre-calculate combined text and word set for fast O(1) word boundary checks."""
    normalized_variants = _normalized_url_variants(text_lower)
    haystack_with_variants = f"{text_lower} {normalized_variants}".strip()
    word_set = frozenset(re.findall(r"\w+", haystack_with_variants))
    return haystack_with_variants, word_set


def _compile_profiles_index(
    profiles: List[Dict[str, Any]],
) -> tuple[
    dict[str, list[tuple[int, int]]],
    list[tuple[str, list[tuple[int, int]]]],
    dict[str, list[tuple[int, int]]],
    dict[str, dict[str, Any]],
]:
    """Index profiles by term for fast lookup.

    Returns:
        fast_terms: Map of alphanumeric terms to (profile_index, impact_type)
        slow_terms: List of (term, impacts) for non-alphanumeric or path-like terms
        all_impacts: Combined map for all terms
        issue_index: ``{"exact": {KEY: [idx]}, "prefix": {PFX: idx | None}}`` from
            declared ``jira_issue_key`` values. A prefix owned by more than one
            profile maps to ``None``: two profiles billing into the same Jira
            project cannot be told apart by the prefix, and guessing between them
            would move hours between customers, so the signal is dropped instead.
    """
    term_to_impacts: dict[str, list[tuple[int, int]]] = {}

    def add_term(term: Any, idx: int, impact: int):
        clean = str(term).strip().lower()
        if not clean:
            return
        if clean not in term_to_impacts:
            term_to_impacts[clean] = []
        term_to_impacts[clean].append((idx, impact))

    for i, profile in enumerate(profiles):
        for term in profile.get("match_terms") or []:
            clean_term = str(term).strip().lower()
            if not clean_term:
                continue
            if clean_term in GENERIC_TOOL_TERMS:
                impact = _IMPACT_GENERIC
            elif _is_path_like_term(clean_term):
                impact = _IMPACT_PATH
            else:
                impact = _IMPACT_NORMAL
            add_term(clean_term, i, impact)

        name_lower = profile["name"].lower()
        if name_lower:
            add_term(name_lower, i, _IMPACT_NAME)

        for url in profile.get("tracked_urls") or []:
            impact = _IMPACT_URL_BROAD if is_over_broad_tracked_url(url) else _IMPACT_URL
            add_term(url, i, impact)

    fast_terms: dict[str, list[tuple[int, int]]] = {}
    slow_terms: list[tuple[str, list[tuple[int, int]]]] = []
    for term, impacts in term_to_impacts.items():
        if term.isalnum() and not _is_path_like_term(term):
            fast_terms[term] = impacts
        else:
            slow_terms.append((term, impacts))

    exact_keys: dict[str, list[int]] = {}
    prefix_owner: dict[str, Any] = {}
    for i, profile in enumerate(profiles):
        key = str(profile.get("jira_issue_key") or "").strip().upper()
        if not key:
            continue
        exact_keys.setdefault(key, []).append(i)
        prefix = _issue_key_prefix(key)
        if not prefix:
            continue
        if prefix in prefix_owner and prefix_owner[prefix] != i:
            prefix_owner[prefix] = None  # ambiguous — see the docstring
        else:
            prefix_owner.setdefault(prefix, i)

    # A key two profiles both declare is as ambiguous as a shared prefix, and
    # ranking it would hand the hours to whichever profile the config lists
    # first. Refused for the same reason the prefix case is: picking between two
    # customers by list order is not a decision this code gets to make.
    exact_keys = {key: idxs for key, idxs in exact_keys.items() if len(idxs) == 1}

    issue_index = {"exact": exact_keys, "prefix": prefix_owner}
    return fast_terms, slow_terms, term_to_impacts, issue_index


_LAST_PROFILES_DATA: tuple[Any, Any, Any] | None = None


def _get_compiled_index(profiles: List[Dict[str, Any]]) -> Any:
    """Caching wrapper to avoid re-compiling the index for the same profiles list."""
    global _LAST_PROFILES_DATA
    # Fingerprint to detect mutation of the same list object (common in tests).
    # We include all profile names to catch renames or project swaps in the same list.
    fingerprint = (len(profiles), tuple(p.get("name") for p in profiles))
    if (
        _LAST_PROFILES_DATA is None
        or _LAST_PROFILES_DATA[0] is not profiles
        or _LAST_PROFILES_DATA[1] != fingerprint
    ):
        _LAST_PROFILES_DATA = (profiles, fingerprint, _compile_profiles_index(profiles))
    return _LAST_PROFILES_DATA[2]


def _matches_term(term: str, haystack: str, word_set: Optional[Set[str]] = None) -> bool:
    """True when term appears in haystack, respecting word boundaries for plain terms."""
    if not term:
        return False
    if word_set is not None and term.isalnum() and not _is_path_like_term(term):
        return term in word_set
    if term not in haystack:
        return False
    # If it's a path or contains special characters (hyphens, dots, spaces, etc.),
    # it's likely a specific code, domain, or multi-word phrase that we can
    # safely match anywhere.
    if _is_path_like_term(term) or not term.isalnum():
        return True
    # Plain alphanumeric words must respect word boundaries to avoid 'cat' matching 'category'.
    pattern = rf"\b{re.escape(term)}\b"
    return bool(re.search(pattern, haystack))


def classify_project(text: str, profiles: List[Dict[str, Any]], fallback: str) -> str:
    """The profile ``text`` belongs to, or ``fallback``.

    Matching is a **ladder, not a score** (``docs/product/agent-context.md`` →
    *Project matching*). An explicit binding — a specific ``tracked_urls`` entry —
    is rank 1 and wins outright; everything below it is still resolved by the
    additive score it always used.

    That distinction matters because the score is a *sum*: before the binding tier
    existed, three ordinary ``match_terms`` (3.0) outranked one ``tracked_urls``
    hit (2.0), so the most deliberate signal in the config lost to three casual
    ones and hours moved to the wrong customer. Adding weight to the URL would not
    have fixed it — any weight is eventually out-summed by enough weak terms.
    Recorded as D1 in ``docs/specs/project-field-detection-signals.md`` §11.

    Two profiles that both match a URL are separated by the longest URL match, so
    a per-conversation entry beats a broader one on the same host. An entry that
    ``is_over_broad_tracked_url`` rejects never reaches the tier at all.
    """
    if not text:
        return fallback

    fast_terms, slow_terms, all_impacts, issue_index = _get_compiled_index(profiles)
    haystack_with_variants, word_set = _prepare_haystack_and_word_set(text.lower())

    matched_terms = set()
    # 1. Fast path: alphanumeric terms that are definitely in the text's word set.
    for term in fast_terms.keys() & word_set:
        matched_terms.add(term)

    # 2. Slow path: path-like or special-char terms.
    # Only check them if the term appears as a substring in the haystack.
    for term, _ in slow_terms:
        if term in haystack_with_variants:
            if _matches_term(term, haystack_with_variants, word_set=word_set):
                matched_terms.add(term)

    num_profs = len(profiles)
    issue_exact = [0] * num_profs
    issue_prefix = [0] * num_profs
    # Rank 3 of the ladder. Skipped entirely when no profile declares a
    # jira_issue_key, which is the common config — the regex never runs.
    if issue_index["exact"]:
        for key in _issue_keys_in(text):
            for idx in issue_index["exact"].get(key, ()):
                issue_exact[idx] += 1
            owner = issue_index["prefix"].get(_issue_key_prefix(key))
            if owner is not None and not issue_index["exact"].get(key):
                issue_prefix[owner] += 1

    if not matched_terms and not any(issue_exact) and not any(issue_prefix):
        return fallback

    scores = [0.0] * num_profs
    specifics = [0] * num_profs
    generics = [0] * num_profs
    lens = [0] * num_profs
    counts = [0] * num_profs
    bindings = [0] * num_profs
    binding_lens = [0] * num_profs
    broad_urls = [False] * num_profs

    # Issue-key evidence also has to clear the floor below, or a profile matched
    # only by its key would be dropped before ranking ever sees the tier.
    #
    # An exact hit is a declaration and takes the tier below. A prefix hit is an
    # *inference* — a key the operator never declared, whose Jira project exactly
    # one profile does.
    #
    # The inference is weighted **below one ordinary term**, not at repo-path
    # weight. It still clears the floor on its own, because it sets a specific
    # hit, so it can classify an event nothing else claims; but a single genuine
    # match_term or profile-name hit for another customer now outranks it. At
    # 2.0 it did the opposite of what this comment promised.
    for i in range(num_profs):
        if issue_exact[i]:
            scores[i] += 2.0
            specifics[i] += 1
        elif issue_prefix[i]:
            scores[i] += _ISSUE_PREFIX_WEIGHT
            specifics[i] += 1

    # 3. Single-pass scoring: accumulate rank components for all matching profiles.
    for term in matched_terms:
        t_len = len(term)
        for idx, impact in all_impacts[term]:
            lens[idx] += t_len
            if impact == _IMPACT_GENERIC:
                scores[idx] += 0.25
                generics[idx] += 1
                counts[idx] += 1
            elif impact == _IMPACT_PATH:
                scores[idx] += 2.0
                specifics[idx] += 1
                counts[idx] += 1
            elif impact == _IMPACT_NORMAL:
                scores[idx] += 1.0
                specifics[idx] += 1
                counts[idx] += 1
            elif impact == _IMPACT_NAME:
                scores[idx] += 1.0
                specifics[idx] += 1
            elif impact == _IMPACT_URL:
                bindings[idx] += 1
                # Longest match, not the sum of matched lengths. One profile
                # listing two overlapping tracked_urls would otherwise add them
                # together and beat another profile's single, longer, more
                # specific URL — the opposite of the documented rule.
                binding_lens[idx] = max(binding_lens[idx], t_len)
                scores[idx] += 2.0
                specifics[idx] += 1
            elif impact == _IMPACT_URL_BROAD:
                broad_urls[idx] = True

    # Counted once however many such entries a project lists: `supabase.com` and
    # `supabase.com/dashboard` are one hint, and must not add up to a term.
    for idx, broad in enumerate(broad_urls):
        if broad:
            scores[idx] += _BROAD_URL_WEIGHT
            specifics[idx] += 1

    best_name = fallback
    # Rank, most significant first:
    #   1. bound        — 1 when a specific tracked_urls entry matched (ladder rank 1)
    #   2. binding_len  — among bound profiles, the longest URL match
    #   3. issue_exact  — an issue key this profile declares (ladder rank 3)
    #   4. weighted_score, specific_hits, total_match_len, -generic_hits, total_matches
    best_rank = (0, 0, 0, 0.0, 0, 0, 0, 0)

    for i in range(num_profs):
        if specifics[i] > 0 or scores[i] >= 1.0:
            rank = (
                1 if bindings[i] else 0,
                binding_lens[i],
                1 if issue_exact[i] else 0,
                scores[i],
                specifics[i],
                lens[i],
                -generics[i],
                counts[i],
            )
            if rank > best_rank:
                best_rank = rank
                best_name = profiles[i]["name"]

    return best_name


def event_end_ts(event):
    """Local end of an event: ``local_ts``, or its ``span_end`` when it has one.

    Most events are points in time. An event that carries a ``span_end``
    (timezone-aware datetime, e.g. a block in a time-report calendar) covers
    the whole span, so the session it falls in runs at least to that end.
    """
    ts = event["local_ts"]
    span_end = event.get("span_end")
    if span_end is None:
        return ts
    if ts.tzinfo is not None and span_end.tzinfo is not None:
        span_end = span_end.astimezone(ts.tzinfo)
    elif (ts.tzinfo is None) != (span_end.tzinfo is None):
        return ts  # mixed naive/aware: ignore the span rather than guess
    return span_end if span_end > ts else ts


def compute_sessions(entries, gap_minutes=15):
    """Group events into sessions; a gap shorter than ``gap_minutes`` is bridged.

    Events with a ``span_end`` (explicit time blocks) extend the session to
    their end. The gap between two explicit blocks is never bridged: a break
    the user left between two entered blocks is not inferred work. A gap next
    to ordinary point evidence is bridged as before.

    Teams meetings are scheduled context. They never start, extend, or bridge
    a session: sessions are built from the other events, then each meeting
    joins the first session within the gap, or stands alone as a point.

    Chats without a project never make the session of a project longer, or a
    customer would get their time. Those close to such a session are listed in it;
    the others make sessions of their own.
    """
    meetings = [entry for entry in entries if is_teams_meeting(entry)]
    if meetings:
        work = [entry for entry in entries if not is_teams_meeting(entry)]
        return _attach_meetings(compute_sessions(work, gap_minutes), meetings, gap_minutes)
    if not entries:
        return []
    sorted_entries = sorted(entries, key=lambda x: x["local_ts"])
    chats = [event for event in sorted_entries if is_loose_chat(event)]
    if not chats or not any(map(has_project, sorted_entries)):
        return _group_sessions(sorted_entries, gap_minutes)

    others = _group_sessions([event for event in sorted_entries if not is_loose_chat(event)], gap_minutes)
    # An explicit time block keeps its own session too, with a project or not.
    fixed = [any(has_project(e) or "span_end" in e for e in events) for _start, _end, events in others]
    sessions = [session for session, keep in zip(others, fixed) if keep]
    loose = chats + [e for (*_span, events), keep in zip(others, fixed) if not keep for e in events]
    starts = [start for start, _end, _events in sessions]
    near = timedelta(minutes=gap_minutes)
    apart: dict[int, list] = {}
    for event in sorted(loose, key=lambda x: x["local_ts"]):
        ts = event["local_ts"]
        after = bisect_right(starts, ts)  # the session that begins next
        if after and ts - sessions[after - 1][1] < near:
            sessions[after - 1][2].append(event)
        elif after < len(sessions) and starts[after] - ts < near:
            sessions[after][2].append(event)
        else:
            apart.setdefault(after, []).append(event)
    for _start, _end, events in sessions:
        events.sort(key=lambda x: x["local_ts"])
    # Grouped between the other sessions, so that none of them reaches across one.
    for group in apart.values():
        sessions.extend(_group_sessions(group, gap_minutes))
    return sorted(sessions, key=lambda session: session[0])


def _group_sessions(sorted_entries, gap_minutes):
    sessions = []
    first = sorted_entries[0]
    s_start = first["local_ts"]
    s_end_from_span = "span_end" in first
    s_end = event_end_ts(first) if s_end_from_span else s_start
    s_events = [first]

    for event in sorted_entries[1:]:
        ts = event["local_ts"]
        is_span = "span_end" in event
        end = event_end_ts(event) if is_span else ts
        gap_s = (ts - s_end).total_seconds()
        if is_span and s_end_from_span:
            joins = gap_s <= 0
        else:
            joins = gap_s < gap_minutes * 60
        if joins:
            if end > s_end:
                s_end = end
                s_end_from_span = is_span
            s_events.append(event)
        else:
            sessions.append((s_start, s_end, s_events))
            s_start = ts
            s_end = end
            s_end_from_span = is_span
            s_events = [event]

    sessions.append((s_start, s_end, s_events))
    return sessions


def is_teams_meeting(event) -> bool:
    return str(event.get("teams_kind") or "") == "meeting"


def _attach_meetings(sessions, meetings, gap_minutes):
    """Add meetings to nearby sessions without changing any session's bounds."""
    gap = timedelta(minutes=gap_minutes)
    out = [(start, end, list(events)) for start, end, events in sessions]
    standalone = []
    for meeting in meetings:
        ts = meeting["local_ts"]
        for start, end, events in out:
            if start <= ts <= end or start - gap < ts < end + gap:
                events.append(meeting)
                break
        else:
            standalone.append((ts, ts, [meeting]))
    for _start, _end, events in out:
        events.sort(key=lambda event: event["local_ts"])
    return sorted(out + standalone, key=lambda session: session[0])


def session_duration_hours(
    session_events,
    start_ts,
    end_ts,
    min_session_minutes,
    min_session_passive_minutes,
    ai_sources,
):
    from core.sources import PASSIVE_CONTEXT, get_source_role

    # Scheduled meetings are context: they add no time and never affect the floor.
    if session_events:
        session_events = [event for event in session_events if not is_teams_meeting(event)]
        if not session_events:
            return 0.0

    min_h = min_session_minutes / 60
    min_passive_h = min_session_passive_minutes / 60
    session_events = without_loose_chats(session_events)
    sources = {event["source"] for event in session_events}
    roles = {get_source_role(source) for source in sources}
    if session_events and all("span_end" in event for event in session_events):
        minimum = 0.0  # explicit time blocks: the entered duration, no floor
    elif roles and roles <= {PASSIVE_CONTEXT}:
        minimum = 0.0
    elif sources & ai_sources:
        minimum = min_h
    else:
        minimum = min_passive_h
    return max((end_ts - start_ts).total_seconds() / 3600, minimum)


def billable_total_hours(raw_hours, unit):
    if not unit or unit <= 0:
        return raw_hours
    q = raw_hours / unit
    eps = 1e-12
    return math.ceil(q - eps) * unit


def project_billable_raw_hours(
    day_payloads,
    include_agent: bool = False,
    include_presence: bool = False,
) -> float:
    """Raw hours eligible for billing across a project's day payloads.

    Exclusions by default (opt-in restores them):
    - ``agent_hours`` — autonomous work (GH-284 slice 2)
    - ``presence_hours`` — presence-signal / bracketed time (GH-327)

    Mixed attended+agent sessions stay billable (authorship/attendance present).
    Mixed authorship+presence sessions stay billable in Slice 1 except the
    bracketed edge share already folded into ``presence_hours``.
    """
    total = 0.0
    for day_payload in day_payloads.values():
        hours = float(day_payload.get("hours", 0.0))
        if not include_agent:
            hours -= float(day_payload.get("agent_hours", 0.0))
        if not include_presence:
            hours -= float(day_payload.get("presence_hours", 0.0))
        total += max(hours, 0.0)
    return total


def billable_raw_by_project(
    project_reports,
    *,
    reported_hours=None,
    include_agent_billable: bool = False,
    include_presence_billable: bool = False,
) -> dict:
    """Raw billable hours per project for invoice/report (GH-186 / GH-284 / GH-327).

    When ``confirmed``/``edited`` reported_time covers the window
    (``reported_hours`` is a ``{(project, day): hours}`` dict, not ``None``), bill
    those human-approved hours — including manual additions — and ignore observed
    evidence (the D4 adoption switch, matching toggl-/jira-sync). Projects in the
    report but absent from the confirmed set bill 0 in reported mode.

    Before adoption (``reported_hours is None``) fall back to observed hours with
    autonomous agent and presence-signal time excluded by default.
    """
    if reported_hours is not None:
        result = {project: 0.0 for project in project_reports}
        for (project, _day), hours in reported_hours.items():
            result[project] = result.get(project, 0.0) + float(hours)
        return result
    return {
        project: project_billable_raw_hours(
            days,
            include_agent=include_agent_billable,
            include_presence=include_presence_billable,
        )
        for project, days in project_reports.items()
    }


def classify_attendance(events: list[dict]) -> str:
    """Categorize a collection of events as attended, agent, or mixed (GH-284)."""
    has_attended = False
    has_agent = False
    # Optimization (Bolt): Break early once both categories are detected, bypassing
    # remaining loop iterations. Helps keep 'estimate_hours_by_day' at 0.038s on 50k events.
    for event in without_loose_chats(events):
        source = canonical_source_name(str(event.get("source") or ""))
        if source in ATTENDED_SOURCES:
            has_attended = True
        elif source in AGENT_SOURCES:
            has_agent = True
        if has_attended and has_agent:
            break

    if has_attended and has_agent:
        return "mixed"
    if has_agent:
        return "agent"
    return "attended"
