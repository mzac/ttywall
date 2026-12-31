"""Fake Jira REST API (synthetic data, GET only): Cloud /rest/api/3/search/jql (nextPageToken), Data Center
/rest/api/2/search (startAt/total), /field and /myself."""

from __future__ import annotations

import base64
import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC-JIRA-API-TOKEN-0001"
EMAIL = "svc-wall@example.com"
SLA = "customfield_10030"


def sla(breached: bool = False, remaining_ms: int = 3_600_000, paused: bool = False) -> dict[str, Any]:
    return {"id": "1", "name": "Time to resolution", "completedCycles": [],
            "ongoingCycle": {"breached": breached, "paused": paused, "goalDuration": {"millis": 14_400_000},
                             "remainingTime": {"millis": remaining_ms}}}


def issue(key: str, summary: str, created: str, priority: str | None = "Medium", assignee: str | None = None,
          **extra: Any) -> dict[str, Any]:
    return {"id": "1" + key.split("-")[1], "key": key, "fields": {
        "summary": summary, "created": created, "priority": {"name": priority} if priority else None,
        "assignee": {"displayName": assignee, "emailAddress": "dev@example.com"} if assignee else None,
        "project": {"key": key.split("-")[0]}, "description": "SECRET-BODY-TEXT", **extra}}


class FakeJira(FakeBase):
    def __init__(self, flavour: str = "cloud") -> None:
        super().__init__()
        self.flavour = flavour
        self.searches: dict[str, list[dict[str, Any]]] = {}  # substring of jql -> issues
        self.bad_jql: set[str] = set()
        self.raw: str | None = None
        self.limited = False
        self.fields_seen: list[str] = []
        self.jqls: list[str] = []
        self.counted: list[str] = []  # JQL of every approximate count
        self.no_count = False  # a site without the count endpoint
        self.fields: list[dict[str, Any]] = []  # the field list
        self.no_fields = 0  # HTTP status the field list is refused with
        self.field_reads = 0
        self.sla_counts: tuple[int, int] | None = None  # (breached or at risk, breached) of an SLA query
        self.sla_jqls: list[str] = []
        self.sla_status = 0  # HTTP status an SLA count fails with

    def allowed(self, method: str, path: str) -> bool:
        if method == "POST":
            return path == "/rest/api/3/search/approximate-count"
        return method == "GET" and path in ("/rest/api/3/search/jql", "/rest/api/2/search", "/rest/api/3/myself",
                                            "/rest/api/2/myself", "/rest/api/3/field",
                                            "/rest/api/2/field")

    def _auth_ok(self, request: web.Request) -> bool:
        a = request.headers.get("Authorization", "")
        if self.flavour == "cloud":
            return a == "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
        return a == f"Bearer {TOKEN}"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if not self._auth_ok(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.limited:
            return web.json_response({}, status=429, headers={"Retry-After": "30"})
        p = request.path
        if p.endswith("/myself"):
            return web.json_response({"accountId": "x", "displayName": "SECRET-ACCOUNT-NAME"})
        if p.endswith("/field"):
            self.field_reads += 1
            if self.no_fields:
                return web.json_response({}, status=self.no_fields)
            return web.json_response(self.fields)
        jql = (await request.json())["jql"] if request.method == "POST" else request.query["jql"]
        if "cf[" in jql:  # an SLA count
            self.sla_jqls.append(jql)
            if self.sla_status:
                return web.json_response({}, status=self.sla_status, headers={"Retry-After": "30"})
            if self.sla_counts is None:
                return web.json_response({"errorMessages": ["no such field"]}, status=400)
            n = self.sla_counts[0 if "remaining(" in jql else 1]
            return web.json_response({"count": n} if request.method == "POST" else {"total": n, "issues": []})
        if request.method == "POST":
            jql = (await request.json())["jql"]
            self.counted.append(jql)
            if self.no_count:
                return web.json_response({}, status=404)
            found = next((v for k, v in self.searches.items() if k in jql), [])
            return web.json_response({"count": len(found)})
        q = request.query
        jql = q["jql"]
        self.jqls.append(jql)
        self.fields_seen.append(q.get("fields", ""))
        if any(b in jql for b in self.bad_jql):
            return web.json_response({"errorMessages": ["bad jql SECRET-JQL"]}, status=400)
        issues: list[dict[str, Any]] = []
        for k, v in self.searches.items():
            if k in jql:
                issues = v
                break
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        size = int(q.get("maxResults", "50"))
        if p == "/rest/api/3/search/jql":
            start = int(q["nextPageToken"].split("-")[1]) if "nextPageToken" in q else 0
            page = issues[start:start + size]
            body: dict[str, Any] = {"issues": page}
            if start + size < len(issues):
                body["nextPageToken"] = f"tok-{start + size}"
            else:
                body["isLast"] = True
            return web.Response(text=json.dumps(body), content_type="application/json")
        start = int(q.get("startAt", "0"))
        return web.json_response({"startAt": start, "maxResults": size, "total": len(issues),
                                  "issues": issues[start:start + size]})
