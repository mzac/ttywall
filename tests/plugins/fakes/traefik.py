"""Fake Traefik API (synthetic data, GET only)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeTraefik(FakeBase):
    def __init__(self, token: str | None = None) -> None:
        super().__init__()
        self.token = token
        self.data: dict[str, list[dict[str, Any]]] = {
            "routers": [{"name": "web@docker", "status": "enabled", "service": "web@docker",
                         "rule": "Host(`www.example.com`)"},
                        {"name": "api@docker", "status": "enabled", "service": "api@docker"}],
            "services": [{"name": "web@docker", "status": "enabled",
                          "serverStatus": {"http://192.0.2.10:80": "UP"}},
                         {"name": "api@docker", "status": "enabled"}],
            "middlewares": [{"name": "auth@file", "status": "enabled"}],
        }
        self.raw: str | None = None
        self.status_override: int | None = None
        self.page_size: int | None = None  # force pagination

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        parts = request.path.strip("/").split("/")
        if request.path == "/api/overview":
            return web.json_response({"http": {"routers": {"total": len(self.data["routers"])}}})
        if len(parts) != 3 or parts[:2] != ["api", "http"] or parts[2] not in self.data:
            return web.Response(status=404)
        rows = self.data[parts[2]]
        page = int(request.query.get("page", 1))
        size = self.page_size or int(request.query.get("per_page", 100))
        chunk = rows[(page - 1) * size: page * size]
        more = page * size < len(rows)
        return web.json_response(chunk, headers={"X-Next-Page": str(page + 1 if more else page)})
