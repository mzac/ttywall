"""A fake Speedtest Tracker /api/v1 (synthetic data). Only GET is allowed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

T0 = datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc)


def result(n: int, down_mbps: float = 940.0, up_mbps: float = 480.0, ping: float = 11.2, status: str = "completed") -> dict[str, Any]:
    """Run ``n`` (higher = newer), as Speedtest Tracker 1.x returns it: download/upload in bytes per second."""
    return {"id": n, "service": "ookla", "ping": ping, "download": int(down_mbps * 1e6 / 8), "upload": int(up_mbps * 1e6 / 8),
            "download_bits": int(down_mbps * 1e6), "upload_bits": int(up_mbps * 1e6), "status": status,
            "healthy": None, "created_at": (T0 + timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")}


class FakeSpeedtest(FakeBase):
    def __init__(self, token: str = "synthetic-speedtest-token-0001") -> None:
        super().__init__()
        self.token = token
        self.results: list[dict[str, Any]] = [result(n) for n in range(1, 6)]
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"message": "Unauthenticated."}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        ordered = sorted(self.results, key=lambda r: r["created_at"], reverse=True)
        if request.path == "/api/v1/results":
            return web.json_response({"data": ordered[: int(request.query.get("per_page", 25))], "message": "ok"})
        if request.path == "/api/v1/results/latest":
            return web.json_response({"data": ordered[0] if ordered else None, "message": "ok"})
        return web.json_response({"error": "not found"}, status=404)
