"""A fake Sonarr-family server: /system/status and /health under /api/v3 (or another prefix)."""

from __future__ import annotations

from aiohttp import web

from .base import FakeBase


class FakeServarr(FakeBase):
    def __init__(self, api_key: str = "synthetic-arr-key-0001", prefix: str = "/api/v3") -> None:
        super().__init__()
        self.api_key = api_key
        self.prefix = prefix
        self.version = "4.0.1.929"
        self.health: list[dict] = []
        self.raw: str | None = None  # answer /health with this text (malformed answers)

    def set_health(self, source: str, type_: str, message: str = "") -> None:
        self.health = [h for h in self.health if not (h["source"] == source and h["message"] == message)]
        self.health.append({"source": source, "type": type_, "message": message})

    def clear_health(self) -> None:
        self.health = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Api-Key") != self.api_key:
            return web.json_response({"error": "Unauthorized"}, status=401)
        if request.path == f"{self.prefix}/system/status":
            return web.json_response({"appName": "Sonarr", "version": self.version})
        if request.path == f"{self.prefix}/health":
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.json_response(self.health)
        return web.json_response({"error": "not found"}, status=404)
