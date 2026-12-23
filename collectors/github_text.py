"""What the person wrote on GitHub: pull request descriptions, comments and reviews.

The events feed carries comment and review text, but since October 2025 a pull
request in it has only a number. Titles and descriptions are read from the
repository's pull request list, one request per repository, with the token of the
account whose events they belong to.

The text goes in an event's own ``text`` field, never in ``detail``: ``detail`` is
kept in the evidence store, which can be synced to a git repository, and a
customer's private text must not travel with it. It must also stay the same
between runs, since it identifies the event.
"""

from __future__ import annotations

import html
import re
import time
from http.client import HTTPException
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError

MAX_TEXT = 600
#: A comment shorter than this ("LGTM", "done") says nothing about the work.
MIN_WORDS_CHARS = 20
#: Without a token GitHub allows 60 requests an hour, so few are spent on titles.
MAX_REPOS = 20
MAX_REPOS_WITHOUT_TOKEN = 5
PULLS_DEADLINE_S = 20

_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_DROP_BLOCKS_RE = re.compile(r"<!--.*?(?:-->|\Z)|```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.DOTALL)
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_URL_RE = re.compile(r"https?://\S+")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
#: Everything from such a heading on is about checking the change, not about what it does.
_STOP_HEADING_RE = re.compile(r"^(?:test|validation|verification|checklist|how to test|screenshots?|så testar)", re.IGNORECASE)
#: Quotes are someone else's words; tables, rules and task boxes are not sentences.
_SKIP_LINE_RE = re.compile(
    r"^\s*(?:>|\||[-*_]{3,}\s*$|[-*+]\s+\[[ xX]\]|/\w+|[\W_]*(?:generated (?:with|by)|requested by|co-authored-by|signed-off-by)\b)",
    re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_MENTION_RE = re.compile(r"(?<![\w/])@[\w-]+(?:\[bot\])?[,:]?\s*")

_PULL_EVENTS = {"PullRequestEvent", "PullRequestReviewEvent", "PullRequestReviewCommentEvent"}


def plain_text(markdown: Any, limit: int = MAX_TEXT) -> str:
    """The sentences in a GitHub text, without markup, code, quotes, check lists and footers."""
    if not isinstance(markdown, str):
        return ""
    lines: List[str] = []
    for raw in _without_indented_code(_DROP_BLOCKS_RE.sub("\n", markdown).splitlines()):
        heading = _HEADING_RE.match(raw)
        if heading:
            if lines and _STOP_HEADING_RE.match(heading.group(1).strip(" *_")):
                break
            continue
        if _SKIP_LINE_RE.match(raw):
            continue
        text = _LINK_RE.sub(r"\1", _IMAGE_RE.sub("", raw))
        text = _MENTION_RE.sub("", _URL_RE.sub("", _TAG_RE.sub("", text)))
        text = " ".join(_BULLET_RE.sub("", text).replace("**", "").replace("`", "").split())
        text = html.unescape(text).strip()
        if text:
            lines.append(text)
    return _cut(" ".join(lines), limit)


def _without_indented_code(rows: List[str]) -> List[str]:
    """``rows`` without code marked by four spaces. In a list such lines are nested items, so they stay."""
    kept: List[str] = []
    after_blank, in_list, in_code = True, False, False
    for row in rows:
        if not row.strip():
            after_blank = True
            continue
        indented = row.startswith(("    ", "\t"))
        in_code = indented and not in_list and (after_blank or in_code)
        if not in_code:
            kept.append(row)
            if _BULLET_RE.match(row):
                in_list = True
            elif after_blank and not row[0].isspace():
                in_list = False
        after_blank = False
    return kept


def _cut(text: str, limit: int) -> str:
    """At most ``limit`` characters, ending at a word."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def _joined(title: str, words: str) -> str:
    if not title or not words:
        return title or words
    return _cut(f"{title}{'' if title.endswith(('.', '!', '?')) else '.'} {words}", MAX_TEXT)


def event_text(event: Dict[str, Any], pull: Optional[Dict[str, str]]) -> str:
    """The pull request or issue the event is about, and what the person wrote in that event.

    ``pull`` is its entry from ``read_pulls``. The description counts once, when the pull
    request was opened, so work is not described again on the day it is merged.
    """
    kind, payload = event.get("type"), event.get("payload") or {}
    issue = payload.get("issue") or {}
    title = " ".join(str((pull or {}).get("title") or issue.get("title") or "").split())
    words = ""
    if kind == "PullRequestEvent" and payload.get("action") == "opened":
        words = (pull or {}).get("words", "")
    elif kind == "IssuesEvent" and payload.get("action") == "opened":
        words = plain_text(issue.get("body"))
    elif kind in ("IssueCommentEvent", "PullRequestReviewCommentEvent", "CommitCommentEvent"):
        words = plain_text((payload.get("comment") or {}).get("body"))
    elif kind == "PullRequestReviewEvent":
        words = plain_text((payload.get("review") or {}).get("body"))
    return _joined(title, words if len(words) >= MIN_WORDS_CHARS else "")


def pull_number(event: Dict[str, Any]) -> Optional[int]:
    if event.get("type") not in _PULL_EVENTS:
        return None
    number = ((event.get("payload") or {}).get("pull_request") or {}).get("number")
    return number if isinstance(number, int) else None


def read_pulls(
    events: List[Dict[str, Any]],
    *,
    base: str,
    has_token: bool,
    fetch: Callable[[str], Any],
    notes: List[str],
) -> Dict[tuple[str, int], Dict[str, str]]:
    """``{(repo, number): {"title", "words"}}`` for the pull requests in ``events``.

    A repository that cannot be read costs only its own texts. The reason goes in ``notes``.
    """
    asked: Dict[str, set[int]] = {}
    for event in events:
        repo = str((event.get("repo") or {}).get("name") or "")
        number = pull_number(event)
        if number is not None and _REPO_RE.fullmatch(repo):
            asked.setdefault(repo, set()).add(number)
    repos = list(asked)
    allowed = MAX_REPOS if has_token else MAX_REPOS_WITHOUT_TOKEN
    out: Dict[tuple[str, int], Dict[str, str]] = {}
    unread: List[str] = []
    deadline = time.monotonic() + PULLS_DEADLINE_S
    for position, repo in enumerate(repos):
        if position >= allowed or time.monotonic() > deadline:
            unread.extend(f"{name} (not asked)" for name in repos[position:])
            break
        try:
            pulls = fetch(f"{base}/repos/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=100")
        except HTTPError as exc:
            unread.append(f"{repo} (HTTP {exc.code})")
            if exc.code == 429 or (exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0"):
                unread.extend(f"{name} (not asked)" for name in repos[position + 1 :])
                break
            continue
        except (OSError, HTTPException, ValueError):
            unread.append(f"{repo} (no answer)")
            continue
        for pull in pulls if isinstance(pulls, list) else []:
            if isinstance(pull, dict) and isinstance(pull.get("number"), int):
                out[(repo, pull["number"])] = {
                    "title": str(pull.get("title") or "").strip(),
                    "words": plain_text(pull.get("body")),
                }
        # One page is read, so in a busy repository an older pull request can be outside it.
        missing = sorted(number for number in asked[repo] if (repo, number) not in out)
        if missing:
            unread.append(f"{repo} (not among the latest: {', '.join(f'#{number}' for number in missing)})")
    if unread:
        notes.append("no pull request text from " + ", ".join(unread))
    return out
