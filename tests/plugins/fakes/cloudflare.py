"""Fake Cloudflare API v4 (zones, accounts, tunnels, DNS records; synthetic data, GET only)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeCloudflare(FakeBase):
    def __init__(self, token: str = "synthetic-cf-token-0001") -> None:
        super().__init__()
        self.token = token
        self.zones: list[dict[str, Any]] = [
            {"id": "z1", "name": "example.com", "status": "active", "paused": False},
            {"id": "z2", "name": "example.net", "status": "active", "paused": False}]
        self.tunnels: list[dict[str, Any]] = [
            {"id": "t1", "name": "node1", "status": "healthy", "connections": [{}, {}, {}, {}]},
            {"id": "t2", "name": "node2", "status": "healthy", "connections": [{}, {}]}]
        self.records: dict[str, list[dict[str, Any]]] = {
            "z1": [{"name": "www.example.com", "type": "A", "content": "192.0.2.10"}], "z2": []}
        self.raw: str | None = None
        self.status_override: int | None = None
        self.page_size = 50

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
        if p == "/client/v4/zones":
            return self._page(request, self.zones)
        if p == "/client/v4/accounts":
            return self._page(request, [{"id": "acc1", "name": "Synthetic"}])
        if p == "/client/v4/accounts/acc1/cfd_tunnel":
            if request.query.get("is_deleted") != "false":
                return web.Response(status=400)
            return self._page(request, self.tunnels)
        if p.startswith("/client/v4/zones/") and p.endswith("/dns_records"):
            zid = p.split("/")[4]
            rows = [r for r in self.records.get(zid, []) if r["name"] == request.query.get("name")
                    and request.query.get("type", r["type"]) == r["type"]]
            return self._page(request, rows)
        return web.Response(status=404)
