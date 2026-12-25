"""A pretend Lovable for tests: sign-in, projects, messages and edits. Nothing leaves the machine.

The answers have the shape Lovable's MCP server gave on 2026-12-23: newest
messages first, edits oldest first *within* a page, no author on a message.
"""

import hashlib
import io
import json
from base64 import urlsafe_b64encode
from email.message import Message
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

PORTAL = "11111111-1111-4111-8111-111111111111"
SHARED = "22222222-2222-4222-8222-222222222222"
OLD = "33333333-3333-4333-8333-333333333333"


class _Response(io.BytesIO):
    def __init__(self, body, content_type="application/json", headers=None):
        super().__init__(body)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        for key, value in (headers or {}).items():
            self.headers[key] = value


class FakeLovable:
    def __init__(self, *, sse=True):
        self.sse = sse
        self.valid = {"access-1"}
        self.refresh = "refresh-1"
        self.issued = 1
        self.challenge = ""
        self.registered = None
        self.calls = []
        self.requests = []
        self.fail_after = None
        self.page_size = 3
        self.projects = [
            {"id": PORTAL, "name": "Customer portal", "owner_id": "user-me", "last_edited_at": "2026-11-05T15:00:00Z"},
            {"id": SHARED, "name": "Shared shop", "owner_id": "user-other", "last_edited_at": "2026-11-05T12:00:00Z"},
            {"id": OLD, "name": "Old site", "owner_id": "user-me", "last_edited_at": "2025-01-01T10:00:00Z"},
        ]
        self.messages = {PORTAL: [], SHARED: [], OLD: []}
        self.edits = {PORTAL: [], SHARED: [], OLD: []}

    def prompt(self, project, at, text="SECRET PROMPT"):
        number = len(self.messages[project])
        self.messages[project].append(
            {"message_id": f"user-{number}", "role": "user", "content": text, "status": "accepted", "created_at": at}
        )

    def change(self, project, at, title, kind="ai_update"):
        number = len(self.edits[project])
        self.messages[project].append(
            {"message_id": f"ai-{number}", "role": "assistant", "content": "SECRET ANSWER", "created_at": at}
        )
        self.edits[project].append({"id": f"edt-{number}", "type": kind, "commit_message": title, "created_at": at})

    def tools_called(self):
        return [name for name, _arguments in self.calls]

    # -- transport ---------------------------------------------------------

    def open(self, request, timeout=None):
        self.requests.append(request)
        url = urlparse(request.full_url)
        body = request.data or b""
        if url.path == "/.well-known/oauth-protected-resource":
            return self._json({"authorization_servers": ["https://auth.lovable.test"]})
        if url.netloc == "auth.lovable.test" and url.path == "/.well-known/oauth-authorization-server":
            base = "https://auth.lovable.test"
            return self._json({
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register",
            })
        if url.path == "/register":
            self.registered = json.loads(body)
            return self._json({"client_id": "client-1"})
        if url.path == "/token":
            return self._token({k: v[0] for k, v in parse_qs(body.decode()).items()}, request)
        if url.netloc == "mcp.lovable.dev" and url.path == "":
            return self._mcp(json.loads(body), request)
        raise HTTPError(request.full_url, 404, "not found", Message(), None)

    @staticmethod
    def _json(data, headers=None):
        return _Response(json.dumps(data).encode(), headers=headers)

    def _token(self, form, request):
        if form["grant_type"] == "authorization_code":
            digest = urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            good = form["code"] == "code-1" and digest == self.challenge
        else:
            good = form["refresh_token"] == self.refresh
        if not good:
            raise HTTPError(request.full_url, 400, "invalid_grant", Message(), None)
        self.issued += 1
        self.refresh = f"refresh-{self.issued}"
        access = f"access-{self.issued}"
        self.valid = {access}
        return self._json({"access_token": access, "refresh_token": self.refresh, "expires_in": 3600})

    def _mcp(self, message, request):
        if request.get_header("Authorization", "").removeprefix("Bearer ") not in self.valid:
            raise HTTPError(request.full_url, 401, "unauthorized", Message(), None)
        if "id" not in message:
            return _Response(b"")
        result = {}
        if message["method"] == "tools/call":
            params = message["params"]
            self.calls.append((params["name"], params["arguments"]))
            if self.fail_after is not None and len(self.calls) > self.fail_after:
                raise HTTPError(request.full_url, 503, "busy", Message(), None)
            data = getattr(self, f"_{params['name']}")(params["arguments"])
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
        answer = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        headers = {"Mcp-Session-Id": "s-1"}
        if self.sse:
            text = f"event: message\ndata: {json.dumps(answer)}\n\n"
            return _Response(text.encode(), "text/event-stream", headers)
        return self._json(answer, headers)

    # -- tools -------------------------------------------------------------

    def _get_me(self, _arguments):
        return {"id": "user-me", "name": "Test Person", "email": "person@example.test"}

    def _list_workspaces(self, _arguments):
        return {"data": [{"id": "ws-1", "name": "Studio"}], "pagination": {"has_more": False, "next_cursor": None}}

    def _list_projects(self, _arguments):
        return {"data": self.projects, "pagination": {"has_more": False, "next_cursor": None}}

    def _page(self, rows, arguments):
        """Newest first; the cursor is the time of the last row, as an id would be."""
        rows = sorted(rows, key=lambda row: row["created_at"], reverse=True)
        cursor = arguments.get("cursor")
        rows = [row for row in rows if not cursor or row["created_at"] < cursor]
        page = rows[: self.page_size]
        more = len(rows) > len(page)
        return page, {"has_more": more, "next_cursor": page[-1]["created_at"] if more else None}

    def _list_messages(self, arguments):
        page, pagination = self._page(self.messages[arguments["project_id"]], arguments)
        return {"data": page, "pagination": pagination}

    def _list_edits(self, arguments):
        page, pagination = self._page(self.edits[arguments["project_id"]], arguments)
        return {"data": page[::-1], "pagination": pagination}
