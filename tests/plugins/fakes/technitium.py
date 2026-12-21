"""A fake Technitium DNS Server HTTP API (synthetic data). Only GET is allowed; the token is a query parameter."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeTechnitium(FakeBase):
    def __init__(self, token: str = "synthetic-technitium-token-0001") -> None:
        super().__init__()
        self.token = token
        self.stats: dict[str, Any] = {"stats": {"totalQueries": 12000, "totalBlocked": 3000, "totalClients": 14,
                                                "zones": 5}, "topBlockedDomains": [{"name": "ads.example.net",
                                                                                    "hits": 321}]}
        self.settings: dict[str, Any] = {"version": "13.0-synthetic", "enableBlocking": True,
                                         "temporaryDisableBlockingTill": None}
        self.zones: list[dict[str, Any]] = [
            {"name": "example.com", "type": "Primary", "disabled": False},
            {"name": "example.net", "type": "Secondary", "disabled": False, "isExpired": False,
             "syncFailed": False}]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.api_status: str | None = None  # a Technitium "status" other than ok
        self.error_message = ""

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.query.get("token") != self.token:
            return web.json_response({"status": "invalid-token", "errorMessage": "Invalid token or session expired."})
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if self.api_status:
            return web.json_response({"status": self.api_status, "errorMessage": self.error_message})
        if request.path == "/api/dashboard/stats/get":
            return web.json_response({"status": "ok", "response": self.stats})
        if request.path == "/api/settings/get":
            return web.json_response({"status": "ok", "response": self.settings})
        if request.path == "/api/zones/list":
            return web.json_response({"status": "ok", "response": {"pageNumber": 1, "zones": self.zones}})
        return web.json_response({"status": "error", "errorMessage": "not found"}, status=404)
