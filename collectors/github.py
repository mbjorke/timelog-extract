"""GitHub activity via REST API (optional; requires username).

Public events for any login; private ones too for a login whose own token is known.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.client import HTTPException
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError
from urllib.request import Request

from collectors.github_text import event_text, pull_number, read_pulls
from core.cli_options import package_version
from core.http_security import build_https_opener
from core.sources import GITHUB_SOURCE

_github_opener = None


def urlopen(req: Request, timeout: int = 30):
    # Performance Optimization: Lazy-load HTTPS openers to avoid module-level SSL Context/CA Cert initialization.
    # Prior to this change, importing github, jira, and toggl collectors executed ssl.create_default_context()
    # and set_default_verify_paths() synchronously on every Gittan CLI invocation.
    # Lazy-loading reduces end-to-end report execution from ~1.02s to ~0.94s (~8% speedup).
    global _github_opener
    if _github_opener is None:
        _github_opener = build_https_opener("GitHub")
    return _github_opener.open(req, timeout=timeout)


USER_AGENT = (
    f"timelog-extract/{package_version()} "
    "(+https://github.com/mbjorke/timelog-extract)"
)
PER_PAGE = 100
# GitHub serves the newest 300 events and answers HTTP 422 for the page after them.
MAX_PAGES = 3

DEFAULT_GITHUB_API_BASE = "https://api.github.com"
_ENV_API_BASE = "GITHUB_API_BASE_URL"


def resolve_github_api_base() -> str:
    """REST API root: github.com uses https://api.github.com; Enterprise Server uses https://host/api/v3."""
    raw = (os.environ.get(_ENV_API_BASE) or "").strip()
    base = raw or DEFAULT_GITHUB_API_BASE
    return base.rstrip("/")


def _split_logins(raw: str) -> List[str]:
    if not raw or not raw.strip():
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


def resolve_github_usernames(args: Any) -> List[str]:
    """CLI `--github-user` (comma-separated) overrides `GITHUB_USER` / `GITHUB_LOGIN` plus accounts saved in hive."""
    explicit = getattr(args, "github_user", None)
    if explicit is not None and str(explicit).strip():
        return _split_logins(str(explicit))
    from core.github_accounts import env_logins, stored_accounts

    by_key: Dict[str, str] = {}
    for login in [*env_logins(), *(account["login"] for account in stored_accounts())]:
        by_key.setdefault(login.casefold(), login)
    return list(by_key.values())


def resolve_github_username(args: Any) -> str:
    """First GitHub login, or empty (backward compatibility for single-user callers)."""
    users = resolve_github_usernames(args)
    return users[0] if users else ""


def github_source_enabled(args: Any) -> tuple[bool, Optional[str]]:
    """Return (enabled, disable_reason)."""
    mode = getattr(args, "github_source", "auto")
    if mode == "off":
        return False, "GitHub source disabled via --github-source off"
    users = resolve_github_usernames(args)
    if mode == "on" and not users:
        return False, "GitHub on but no username (use --github-user or GITHUB_USER)"
    if mode == "auto" and not users:
        return False, "no GitHub username (set --github-user or GITHUB_USER for this source)"
    if not users:
        return False, "no GitHub username"
    return True, None


def _parse_github_ts(created_at: str) -> datetime:
    if created_at.endswith("Z"):
        created_at = created_at[:-1] + "+00:00"
    return datetime.fromisoformat(created_at)


def _detail_for_event(ev: Dict[str, Any]) -> str:
    et = ev.get("type") or "unknown"
    repo = (ev.get("repo") or {}).get("name") or "unknown/repo"
    payload = ev.get("payload") or {}

    if et == "PushEvent":
        commits = payload.get("commits") or []
        n = len(commits) if commits else payload.get("size") or 0
        ref = (payload.get("ref") or "").split("/")[-1] or "default"
        # Since October 2025 GitHub leaves the commits out; "0 commits" would be wrong.
        return f"push to {repo} ({n} commits, ref {ref})" if n else f"push to {repo} (ref {ref})"

    if et == "PullRequestEvent":
        pr = payload.get("pull_request") or {}
        action = payload.get("action") or "?"
        num = pr.get("number", "")
        # github.com stopped sending the title in October 2025; Enterprise Server may still do so.
        title = (pr.get("title") or "").strip()
        return f"PR #{num} {action}: {title} ({repo})" if title else f"PR #{num} {action} ({repo})"

    if et == "PullRequestReviewEvent":
        num = (payload.get("pull_request") or {}).get("number", "")
        state = str((payload.get("review") or {}).get("state") or "").replace("_", " ").lower()
        return f"reviewed PR #{num}{f', {state}' if state else ''} ({repo})"

    if et == "PullRequestReviewCommentEvent":
        num = (payload.get("pull_request") or {}).get("number", "")
        return f"review comment on PR #{num} ({repo})"

    if et == "IssueCommentEvent":
        issue = payload.get("issue") or {}
        what = "PR" if "pull_request" in issue else "issue"
        return f"commented on {what} #{issue.get('number', '')} ({repo})"

    if et == "IssuesEvent":
        issue = payload.get("issue") or {}
        title = (issue.get("title") or "").strip() or "(no title)"
        action = payload.get("action") or "?"
        num = issue.get("number", "")
        return f"issue #{num} {action}: {title} ({repo})"

    if et == "CreateEvent":
        ref = payload.get("ref") or ""
        desc = payload.get("description") or ""
        rt = payload.get("ref_type") or "ref"
        extra = f" {desc}" if desc else ""
        return f"created {rt} {ref} in {repo}{extra}"

    if et == "DeleteEvent":
        ref = payload.get("ref") or ""
        return f"deleted {payload.get('ref_type', 'ref')} {ref} in {repo}"

    if et == "ReleaseEvent":
        rel = payload.get("release") or {}
        tag = rel.get("tag_name") or rel.get("name") or "release"
        return f"release {tag} ({repo})"

    if et == "ForkEvent":
        fork = (payload.get("forkee") or {}).get("full_name") or "fork"
        return f"forked {repo} → {fork}"

    if et == "WatchEvent":
        return f"starred {repo}"

    return f"{et} ({repo})"


def _fetch_page(url: str, token: Optional[str], timeout: int = 30) -> List[Dict[str, Any]]:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def collect_public_events(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    *,
    username: str,
    token: Optional[str],
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
    api_base: Optional[str] = None,
    notes: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Fetch a login's events (newest first; GitHub retains ~300 recent events).

    With a token this asks `/users/{username}/events`, which adds private events when the
    token belongs to `username` and is public-only otherwise. A token that may not read it
    falls back to `/events/public`, the only path used without a token.

    What the person wrote is kept in ``text`` (``collectors/github_text.py``). Pull request
    texts that could not be read are named in ``notes``, and so is the day the events
    begin when GitHub has no older ones to give for the period.
    """
    if not username:
        return []

    base = (api_base or resolve_github_api_base()).rstrip("/")
    if not base.lower().startswith("https://"):
        raise ValueError(
            "GitHub API base URL must use HTTPS to prevent token leakage over unencrypted HTTP"
        )

    wanted: List[tuple[Dict[str, Any], datetime]] = []
    # Normalize bounds to aware UTC for comparison
    if dt_from.tzinfo is None:
        dt_from = dt_from.replace(tzinfo=timezone.utc)
    if dt_to.tzinfo is None:
        dt_to = dt_to.replace(tzinfo=timezone.utc)
    dt_from_utc = dt_from.astimezone(timezone.utc)
    dt_to_utc = dt_to.astimezone(timezone.utc)

    oldest: Optional[datetime] = None
    reached_limit = False
    feed = "events" if token else "events/public"
    for page in range(1, MAX_PAGES + 1):
        query = f"per_page={PER_PAGE}&page={page}"
        try:
            try:
                batch = _fetch_page(f"{base}/users/{username}/{feed}?{query}", token)
            except HTTPError as exc:
                if page > 1 or feed == "events/public" or exc.code not in (403, 404):
                    raise
                feed = "events/public"
                batch = _fetch_page(f"{base}/users/{username}/{feed}?{query}", token)
        except HTTPError as exc:
            if page > 1 and exc.code == 422:
                # The end of what GitHub serves; the pages already read are good.
                reached_limit = True
                break
            raise RuntimeError(f"GitHub API HTTP {exc.code}: {exc.reason}") from exc
        except (OSError, HTTPException, ValueError) as exc:
            # A connection lost while reading is no URLError, and must cost only this account.
            reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
            raise RuntimeError(f"GitHub API network error: {reason}") from exc

        if not batch:
            break

        stop_paging = False
        for ev in batch:
            created = ev.get("created_at")
            if not created:
                continue
            ts = _parse_github_ts(created)
            oldest = ts
            if ts > dt_to_utc:
                continue
            if ts < dt_from_utc:
                stop_paging = True
                break
            wanted.append((ev, ts))

        if stop_paging:
            break
        if len(batch) < PER_PAGE:
            break
    else:
        reached_limit = True

    if reached_limit and oldest is not None and notes is not None:
        first_day = oldest.astimezone(dt_from.tzinfo).date().isoformat()
        notes.append(f"GitHub only gives the newest events, so activity before {first_day} may be missing")

    pulls = read_pulls(
        [ev for ev, _ts in wanted],
        base=base,
        has_token=bool(token),
        fetch=lambda url: _fetch_page(url, token, timeout=10),
        notes=notes if notes is not None else [],
    )
    return [
        _row(ev, ts, pulls, username, lambda text: classify_project(text, profiles), make_event) for ev, ts in wanted
    ]


def _row(
    ev: Dict[str, Any],
    ts: datetime,
    pulls: Dict[tuple[str, int], Dict[str, str]],
    username: str,
    classify: Callable[[str], str],
    make_event: Callable[..., Dict[str, Any]],
) -> Dict[str, Any]:
    detail = _detail_for_event(ev)
    repo = (ev.get("repo") or {}).get("name") or ""
    project = classify(f"{repo} {detail}")
    row = make_event(GITHUB_SOURCE, ts, detail, project)
    # The words follow the repository. When something else decided the project, such as a
    # title naming another customer, they could end up in that customer's invoice text.
    if classify(repo) == project:
        number = pull_number(ev)
        text = event_text(ev, pulls.get((repo, number)) if number is not None else None)
        if text:
            row["text"] = text
    row["_github_user"] = username
    eid = ev.get("id")
    if eid is not None:
        row["_github_event_id"] = str(eid)
    return row


def merge_github_public_events(
    batches: List[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Drop duplicate public events (same REST `id`) and strip internal keys."""
    seen_ids: set[str] = set()
    seen_noid: set[tuple[str, str]] = set()
    out: List[Dict[str, Any]] = []
    for batch in batches:
        for ev in batch:
            normalized = dict(ev)
            gid = normalized.pop("_github_event_id", None)
            if gid:
                if gid in seen_ids:
                    continue
                seen_ids.add(gid)
            else:
                key = (
                    normalized.get("detail", ""),
                    normalized["timestamp"].astimezone(timezone.utc).isoformat(),
                )
                if key in seen_noid:
                    continue
                seen_noid.add(key)
            out.append(normalized)
    out.sort(key=lambda e: e["timestamp"])
    return out
