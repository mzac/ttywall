"""Fake Cloudflare API v4 (zones, accounts, tunnels, DNS records, certificate packs, SSL setting and the GraphQL
analytics query; synthetic data, GET only plus POST of a read query to /client/v4/graphql)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeCloudflare(FakeBase):
    def __init__(self, token: str = "synthetic-cf-token-0001") -> None:
        super().__init__()
        self.token = token
        self.zones: list[dict[str, Any]] = [
            {"id": "z1", "name": "example.com", "status": "active", "paused": False, "plan": {"name": "Free Website"}},
            {"id": "z2", "name": "example.net", "status": "active", "paused": False, "plan": {"name": "Pro Website"}}]
        self.tunnels: list[dict[str, Any]] = [
            {"id": "t1", "name": "node1", "status": "healthy", "connections": [{}, {}, {}, {}]},
            {"id": "t2", "name": "node2", "status": "healthy", "connections": [{}, {}]}]
        self.records: dict[str, list[dict[str, Any]]] = {
            "z1": [{"name": "www.example.com", "type": "A", "content": "192.0.2.10"}], "z2": []}
        # certificate packs per zone; expiry as ISO 8601 (synthetic)
        self.packs: dict[str, list[dict[str, Any]]] = {
            "z1": [{"id": "p1", "type": "universal", "status": "active", "certificates": [
                {"id": "c1", "status": "active", "expires_on": "2027-03-01T00:00:00Z"},
                {"id": "c2", "status": "active", "expires_on": "2027-02-20T00:00:00Z"}]}],
            "z2": [{"id": "p2", "type": "universal", "status": "active", "certificates": [
                {"id": "c3", "status": "active", "expires_on": "2027-03-10T00:00:00Z"}]}]}
        self.forbid: set[str] = set()
        self.raw: str | None = None
        self.status_override: int | None = None
        self.page_size = 50
        self.ssl: dict[str, str] = {"z1": "full", "z2": "strict"}
        # hourly analytics per zone: {zone id: [(ISO hour, requests, bytes, threats), ...]}
        self.analytics: dict[str, list[tuple[str, int, int, int]]] = {}
        self.graphql_errors: list[dict[str, Any]] | None = None
        self.queries: list[dict[str, Any]] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" or (method == "POST" and path == "/client/v4/graphql")

    def _page(self, request: web.Request, rows: list[Any]) -> web.Response:
        per = min(int(request.query.get("per_page", 20)), self.page_size)
        page = int(request.query.get("page", 1))
        total = max(1, -(-len(rows) // per))
        return web.json_response({"success": True, "errors": [], "result": rows[(page - 1) * per: page * per],
                                  "result_info": {"page": page, "total_pages": total}})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"success": False, "errors": [{"code": 9109}]}, status=403)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        p = request.path
        if any(f in p for f in self.forbid):
            return web.json_response({"success": False, "errors": [{"code": 10000}]}, status=403)
        if p == "/client/v4/zones":
            return self._page(request, self.zones)
        if p == "/client/v4/accounts":
            return self._page(request, [{"id": "acc1", "name": "Synthetic"}])
        if p == "/client/v4/accounts/acc1/cfd_tunnel":
            if request.query.get("is_deleted") != "false":
                return web.Response(status=400)
            return self._page(request, self.tunnels)
        if p == "/client/v4/graphql":
            return await self._graphql(request)
        if p.startswith("/client/v4/zones/") and p.endswith("/settings/ssl"):
            zid = p.split("/")[4]
            if zid not in self.ssl:
                return web.Response(status=404)
            return web.json_response({"success": True, "errors": [],
                                      "result": {"id": "ssl", "value": self.ssl[zid], "editable": True}})
        if p.startswith("/client/v4/zones/") and p.endswith("/dns_records") and "name" not in request.query:
            rows = self.records.get(p.split("/")[4], [])
            body = {"success": True, "errors": [], "result": rows[:1],
                    "result_info": {"page": 1, "per_page": 1, "count": min(1, len(rows)), "total_count": len(rows)}}
            return web.json_response(body)
        if p.startswith("/client/v4/zones/") and p.endswith("/dns_records"):
            zid = p.split("/")[4]
            rows = [r for r in self.records.get(zid, []) if r["name"] == request.query.get("name")
                    and request.query.get("type", r["type"]) == r["type"]]
            return self._page(request, rows)
        if p.startswith("/client/v4/zones/") and p.endswith("/ssl/certificate_packs"):
            return self._page(request, self.packs.get(p.split("/")[4], []))
        return web.Response(status=404)

    async def _graphql(self, request: web.Request) -> web.Response:
        from ttywall.plugins.cloudflare import TRAFFIC_QUERY

        body = await request.json()
        self.queries.append(body)
        if body.get("query") != TRAFFIC_QUERY or "mutation" in body.get("query", ""):
            self.violations.append(("POST", "graphql: unexpected query"))
            return web.Response(status=400)
        if self.graphql_errors is not None:
            return web.json_response({"data": None, "errors": self.graphql_errors})
        zid = body["variables"]["zone"]
        groups = [{"dimensions": {"datetime": t}, "sum": {"requests": r, "bytes": b, "threats": x}}
                  for t, r, b, x in self.analytics.get(zid, [])]
        return web.json_response({"data": {"viewer": {"zones": [{"httpRequests1hGroups": groups}]}}, "errors": None})
