"""A pretend Cloud Agents API for tests, shaped after its public documentation. Nothing leaves the machine."""

import io
import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse


class FakeCloudAgents:
    def __init__(self):
        self.key = "crsr_" + "k" * 30
        self.agents = []  # oldest first; the API answers newest first
        self.runs = {}
        self.requests = []
        self.page_size = 2
        self.names_repos = True  # the real list does, though its documentation does not say so
        self.refuse = None  # (status, code) for every request
        self.fail_on = ""  # a path that answers 500

    def agent(self, agent_id, name, repo="https://github.com/example/portal", at="2026-11-05T09:00:00Z"):
        self.agents.append(
            {"id": agent_id, "name": name, "status": "IDLE", "env": {"type": "cloud"}, "createdAt": at, "updatedAt": at, "repo": repo}
        )
        self.runs[agent_id] = []

    def run(self, agent_id, at, ended=None):
        runs = self.runs[agent_id]
        run = {"id": f"run-{agent_id}-{len(runs)}", "agentId": agent_id, "status": "FINISHED", "result": "SECRET ANSWER"}
        runs.append({**run, "createdAt": at, "updatedAt": ended or at})
        row = next(a for a in self.agents if a["id"] == agent_id)
        row.update(updatedAt=ended or at, latestRunId=run["id"])

    def open(self, request, timeout=None):
        url = urlparse(request.full_url)
        self.requests.append((request.get_method(), url.path))
        if self.refuse:
            raise self._error(request, *self.refuse)
        if request.get_header("Authorization") != f"Bearer {self.key}":
            raise self._error(request, 401, "unauthorized")
        if self.fail_on and url.path.endswith(self.fail_on):
            raise self._error(request, 500, "internal")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        if parts == ["v1", "agents"]:
            answer = self._page([self._row(a) for a in self.agents], query)
        elif parts[-1] == "runs":
            answer = self._page(self.runs[parts[2]], query)
        else:
            agent = next(a for a in self.agents if a["id"] == parts[2])
            answer = self._row(agent, True)
        return io.BytesIO(json.dumps(answer).encode())

    def _row(self, agent, with_repos=None):
        row = {k: v for k, v in agent.items() if k != "repo"}
        if self.names_repos if with_repos is None else with_repos:
            urls = agent["repo"] if isinstance(agent["repo"], list) else [agent["repo"]]
            row["repos"] = [{"url": url, "startingRef": "main"} for url in urls if url]
        return row

    def _page(self, rows, query):
        rows = list(reversed(rows))
        start = int(query.get("cursor") or 0)
        size = min(self.page_size, int(query.get("limit") or 20))
        answer = {"items": rows[start : start + size]}
        if start + size < len(rows):
            answer["nextCursor"] = str(start + size)
        return answer

    @staticmethod
    def _error(request, status, code):
        body = io.BytesIO(json.dumps({"error": {"code": code, "message": "SECRET DETAIL"}}).encode())
        return HTTPError(request.full_url, status, "refused", {}, body)
