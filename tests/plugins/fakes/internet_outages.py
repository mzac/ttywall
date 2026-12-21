"""Fake IODA /v2/outages/events and Cloudflare Radar /client/v4/radar/annotations/outages (synthetic data)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "cf-radar-token-synthetic"


class FakeOutages(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.ioda: dict[str, list[dict[str, Any]]] = {}  # "country/DE" -> events
        self.annotations: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.status_override: int | None = None
        self.cf_queries: list[dict[str, str]] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/v2/outages/events":
            q = request.query
            loc = f"{q['entityType']}/{q['entityCode']}"
            return web.json_response({"type": "outages.events", "error": None,
                                      "data": [{"location": loc, "datasource": "bgp", **e} for e in self.ioda.get(loc, [])]})
        if request.path == "/client/v4/radar/annotations/outages":
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                return web.json_response({"success": False}, status=403)
            self.cf_queries.append(dict(request.query))
            off, lim = int(request.query.get("offset", 0)), int(request.query.get("limit", 100))
            return web.json_response({"success": True, "result": {"annotations": self.annotations[off:off + lim]}})
        return web.Response(status=404)
