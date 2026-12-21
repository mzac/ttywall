"""Fake ServiceNow instance (synthetic data, GET only plus the OAuth token POST): Table API, Aggregate API, task_sla."""

from __future__ import annotations

import base64
import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

USER = "svc-wall"
PASSWORD = "SYNTHETIC-SNOW-PASSWORD-0001"
CLIENT_ID = "synthetic-client-id"
CLIENT_SECRET = "SYNTHETIC-SNOW-CLIENT-SECRET-0002"
ACCESS = "SYNTHETIC-SNOW-ACCESS-TOKEN-0003"


def sid(n: int) -> str:
    return f"{n:032x}"


def ticket(n: int, number: str, opened: str, priority: str | None = "3", assignee: str | None = None,
           group: str | None = "Network", state: str = "1", title: str = "") -> dict[str, Any]:
    """A row with every field the fake knows (values as with sysparm_display_value=false, dot-walked names); the
    Table API answer holds only the fields named in sysparm_fields."""
    return {"number": number, "sys_id": sid(n), "priority": priority or "", "state": state, "opened_at": opened,
            "assigned_to": sid(900 + n) if assignee else "", "assigned_to.name": assignee or "",
            "assignment_group": sid(800) if group else "", "assignment_group.name": group or "",
            "short_description": title, "description": "SECRET-BODY-TEXT", "caller_id.name": "SECRET-CALLER"}


class FakeServiceNow(FakeBase):
    def __init__(self, auth: str = "basic") -> None:
        super().__init__()
        self.auth = auth
        self.tables: dict[str, list[dict[str, Any]]] = {}  # table -> rows (every query returns them all)
        self.slas: list[dict[str, str]] = []
        self.forbidden: set[str] = set()
        self.bad_query = False
        self.raw: str | None = None
        self.limited: dict[str, str] | None = None
        self.queries: list[tuple[str, str, dict[str, str]]] = []  # (kind, table, query params)
        self.token_requests = 0
        self.revoke = False

    def allowed(self, method: str, path: str) -> bool:
        return (method == "GET" and (path.startswith("/api/now/table/") or path.startswith("/api/now/stats/"))
                or (method == "POST" and path == "/oauth_token.do"))

    def _auth_ok(self, request: web.Request) -> bool:
        a = request.headers.get("Authorization", "")
        if self.auth == "basic":
            return a == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        return a == f"Bearer {ACCESS}" and not self.revoke

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/oauth_token.do":
            form = await request.post()
            self.token_requests += 1
            if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET or \
                    form.get("grant_type") != "client_credentials":
                return web.json_response({"error": "access_denied"}, status=401)
            return web.json_response({"access_token": ACCESS, "token_type": "Bearer", "expires_in": 1800})
        if not self._auth_ok(request):
            return web.json_response({"error": {"message": "User Not Authenticated"}}, status=401)
        if self.limited is not None:
            return web.json_response({}, status=429, headers=self.limited)
        kind, table = request.path.split("/")[3:5]
        q = dict(request.query)
        self.queries.append((kind, table, q))
        if table in self.forbidden:
            return web.json_response({"error": {"message": "Insufficient rights SECRET-ACL"}}, status=403)
        if self.bad_query:
            return web.json_response({"error": {"message": "bad SECRET-QUERY"}}, status=400)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if kind == "stats":
            rows = self.tables.get(table, [])
            by: dict[str, int] = {}
            for r in rows:
                by[r["priority"]] = by.get(r["priority"], 0) + 1
            return web.json_response({"result": [
                {"groupby_fields": [{"field": "priority", "value": p}], "stats": {"count": str(n)}}
                for p, n in sorted(by.items())]})
        if table == "task_sla":
            return web.json_response({"result": self.slas})
        rows = self.tables.get(table, [])[: int(q.get("sysparm_limit", "10000"))]
        if "sysparm_fields" in q:
            fields = q["sysparm_fields"].split(",")
            rows = [{f: r.get(f, "") for f in fields} for r in rows]
        return web.Response(text=json.dumps({"result": rows}), content_type="application/json")
