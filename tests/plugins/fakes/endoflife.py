"""A fake endoflife.date /api/<product>.json (synthetic release tables). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TABLES: dict[str, list[dict[str, Any]]] = {
    "debian": [
        {"cycle": "13", "releaseDate": "2025-08-09", "eol": "2030-06-30", "support": "2028-08-09", "latest": "13.1", "lts": False},
        {"cycle": "12", "releaseDate": "2023-06-10", "eol": "2028-06-10", "support": "2026-06-10", "latest": "12.12", "lts": False},
        {"cycle": "11", "releaseDate": "2021-08-14", "eol": "2026-08-31", "support": "2024-08-14", "latest": "11.11", "lts": False},
        {"cycle": "10", "releaseDate": "2019-07-06", "eol": "2024-06-30", "support": "2022-07-18", "latest": "10.13", "lts": False},
    ],
    "postgresql": [
        {"cycle": "17", "releaseDate": "2024-09-26", "eol": "2029-11-08", "latest": "17.6"},
        {"cycle": "16", "releaseDate": "2023-09-14", "eol": "2028-11-09", "latest": "16.10"},
    ],
    "examplelts": [
        {"cycle": "2", "releaseDate": "2024-01-01", "eol": False, "support": False, "latest": "2.1"},
        {"cycle": "1", "releaseDate": "2022-01-01", "eol": True, "support": True, "latest": "1.9"},
    ],
}


class FakeEndOfLife(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.tables = {k: [dict(c) for c in v] for k, v in TABLES.items()}
        self.raw: str | None = None
        self.status_override: int | None = None

    def count(self, product: str) -> int:
        return sum(1 for _, p in self.requests if p == f"/api/{product}.json")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        name = request.path.removeprefix("/api/").removesuffix(".json")
        if not request.path.startswith("/api/") or name not in self.tables:
            return web.json_response({"error": "not found"}, status=404)
        return web.json_response(self.tables[name])
