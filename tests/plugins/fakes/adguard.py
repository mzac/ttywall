"""A fake AdGuard Home /control API (synthetic data). Only GET is allowed."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeAdGuard(FakeBase):
    def __init__(self, user: str = "synthetic-user", password: str = "synthetic-adguard-pw-0001") -> None:
        super().__init__()
        self.user, self.password = user, password
        self.status: dict[str, Any] = {"protection_enabled": True, "running": True, "version": "v0.107.99-synthetic",
                                       "dns_port": 53}
        self.stats: dict[str, Any] = {"num_dns_queries": 12000, "num_blocked_filtering": 3000,
                                      "avg_processing_time": 0.0123,
                                      "top_blocked_domains": [{"ads.example.net": 321}, {"track.example.net": 12}]}
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        if request.headers.get("Authorization") != want:
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/control/status":
            return web.json_response(self.status)
        if request.path == "/control/stats":
            return web.json_response(self.stats)
        return web.json_response({"error": "not found"}, status=404)
