"""A fake Scrutiny web app (synthetic data). Only GET /api/summary is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def disk(wwn: str, name: str = "sda", model: str = "EXAMPLE DISK 4TB", status: int = 0, temp: int = 34,
         hours: int = 24_000, host: str = "node1", capacity: int = 4_000_787_030_016, label: str = "", archived: bool = False,
         muted: bool = False) -> dict[str, Any]:
    return {"device": {"wwn": wwn, "device_name": name, "model_name": model, "host_id": host, "device_status": status,
                       "device_protocol": "ATA", "capacity": capacity, "label": label, "archived": archived,
                       "muted": muted},
            "smart": {"temp": temp, "power_on_hours": hours, "collector_date": "2026-01-01T00:00:00Z"}}


class FakeScrutiny(FakeBase):
    def __init__(self, token: str | None = None) -> None:
        super().__init__()
        self.token = token
        self.disks: dict[str, Any] = {"0x5000c500aaaa0001": disk("0x5000c500aaaa0001")}
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/summary":
            return web.json_response({"success": True, "data": {"summary": self.disks}})
        return web.json_response({"error": "not found"}, status=404)
