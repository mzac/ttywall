"""A fake JSON HTTP service with several endpoints. Synthetic data; only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeHttpJson(FakeBase):
    def __init__(self, token: str = "synthetic-json-token-0001", header: str | None = None) -> None:
        super().__init__()
        self.token, self.header = token, header  # header None: bearer; else the custom header name
        self.docs: dict[str, Any] = {
            "/api/health": {"status": "ok", "uptime": 86400, "db": {"connected": True, "latency_ms": 12.5},
                            "queues": [{"name": "mail", "depth": 3}, {"name": "jobs", "depth": 25}]},
            "/api/stats": {"temp": 41.5, "a/b": "x", "m~n": 7},
        }
        self.raw: dict[str, str] = {}
        self.status_override: dict[str, int] = {}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        got = request.headers.get(self.header) if self.header else request.headers.get("Authorization")
        want = self.token if self.header else f"Bearer {self.token}"
        if got != want:
            return web.json_response({"error": "unauthorized"}, status=401)
        p = request.path
        if p in self.status_override:
            return web.Response(status=self.status_override[p])
        if p in self.raw:
            return web.Response(text=self.raw[p], content_type="application/json")
        if p in self.docs:
            return web.json_response(self.docs[p])
        return web.json_response({"error": "not found"}, status=404)
