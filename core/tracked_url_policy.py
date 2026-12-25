"""Policy helpers for tracked_urls on hosts that many customers share.

An address such as ``supabase.com/dashboard`` or ``claude.ai/chat`` is open for
every customer's work. As a rule for one project it says which *tool* was used,
not whom the work was for, so it must never outrank a customer's own name.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlparse

MULTI_TENANT_APP_HOSTS = frozenset(
    {
        "chat.openai.com",
        "chatgpt.com",
        "claude.ai",
        "gemini.google.com",
        "www.chat.openai.com",
        "www.chatgpt.com",
        "www.claude.ai",
        "www.gemini.google.com",
    }
)

#: Tools one person uses for several customers. Exact hosts, because a subdomain
#: is often one customer's own (``acme.atlassian.net``, ``acme.vercel.app``).
_SHARED_TOOL_HOSTS = frozenset(
    {
        "app.netlify.com", "app.slack.com", "atlassian.com", "bitbucket.org",
        "calendar.google.com", "canva.com", "console.aws.amazon.com", "console.cloud.google.com",
        "dash.cloudflare.com", "dashboard.stripe.com", "docs.google.com", "drive.google.com",
        "facebook.com", "figma.com", "github.com", "gitlab.com", "google.com", "jira.com",
        "linear.app", "linkedin.com", "lovable.dev", "mail.google.com", "meet.google.com",
        "miro.com", "notion.so", "outlook.office.com", "patreon.com", "perplexity.ai",
        "supabase.com", "teams.microsoft.com", "toggl.com", "track.toggl.com", "trello.com",
        "vercel.com", "youtube.com",
    }
)

# A path segment that names a *route* on a shared host rather than one
# conversation. Since a specific tracked_urls entry now wins its profile the
# binding tier outright (D1), a listing or gallery route left out of this set
# would beat stronger evidence for another customer — so the set covers the
# shared surfaces these hosts expose, not only their chat routes.
_GENERIC_CHAT_ROUTE_SEGMENTS = frozenset(
    {
        "app", "c", "chat", "design", "g", "new", "share",
        "gpts", "explore", "discover", "library", "gallery",
        "project", "projects", "settings", "pricing", "login", "auth",
    }
)

_GENERIC_TOOL_ROUTE_SEGMENTS = _GENERIC_CHAT_ROUTE_SEGMENTS | frozenset(
    {
        "account", "b", "board", "boards", "calendar", "d", "dashboard", "document", "drive",
        "file", "files", "feed", "folders", "forms", "home", "inbox", "mail", "messages",
        "messaging", "my-drive", "notifications", "oauth", "org", "organizations", "presentation",
        "r", "safety", "search", "signin", "signup", "spreadsheets", "t", "timer", "u", "watch",
    }
)

# On these hosts the first segment is an owner, who may be called anything
# ("design", "home"), so only the sites' own reserved routes count as generic.
_CODE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_GENERIC_CODE_HOST_SEGMENTS = frozenset(
    {
        "dashboard", "explore", "issues", "login", "marketplace", "new", "notifications",
        "oauth", "orgs", "pulls", "search", "settings", "signup",
    }
)

#: Query parameters that point out one thing on a generic route.
_IDENTIFYING_PARAMS = frozenset({"id", "list", "project", "q", "query", "v"})


def tracked_url_host_and_segments(raw: str) -> tuple[str, list[str]]:
    cleaned = str(raw or "").strip().lower().rstrip("/")
    if not cleaned:
        return "", []
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        host = parsed.netloc.strip()
        path = parsed.path.strip("/")
    else:
        host, _, path = cleaned.partition("/")
        host = host.split("?", 1)[0].split("#", 1)[0]
        path = path.split("?", 1)[0].split("#", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    segments = [segment for segment in path.split("/") if segment]
    return host, segments


def is_multi_tenant_tracked_url_host(raw: str) -> bool:
    host, _segments = tracked_url_host_and_segments(raw)
    return host in MULTI_TENANT_APP_HOSTS


def _points_at_one_thing(raw: str) -> bool:
    """True when the query or fragment narrows a generic route (``search?q=acme``, ``#label/acme``)."""
    rest, _, fragment = str(raw).strip().lower().partition("#")
    if re.search(r"/[^/]", fragment):
        return True
    return any(key in _IDENTIFYING_PARAMS and value for key, value in parse_qsl(rest.partition("?")[2]))


def is_shared_tool_name(word: str) -> bool:
    """True for a word such as ``supabase``: it names a tool on every customer's pages."""
    names = {host.rsplit(".", 2)[-2] for host in _SHARED_TOOL_HOSTS | MULTI_TENANT_APP_HOSTS}
    return str(word).strip().lower() in names


def is_over_broad_tracked_url(raw: str) -> bool:
    """True when a tracked_urls entry would match unrelated work on a shared host."""
    host, segments = tracked_url_host_and_segments(raw)
    if host in MULTI_TENANT_APP_HOSTS:
        return all(segment in _GENERIC_CHAT_ROUTE_SEGMENTS for segment in segments)
    if host not in _SHARED_TOOL_HOSTS or _points_at_one_thing(raw):
        return False
    if host in _CODE_HOSTS:
        return all(segment in _GENERIC_CODE_HOST_SEGMENTS for segment in segments)
    # "u/0" is which signed-in account, not which document.
    return all(segment in _GENERIC_TOOL_ROUTE_SEGMENTS or re.fullmatch(r"\d", segment) for segment in segments)
