"""A fake Netdata agent/parent API (synthetic data). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def alarm(name: str, chart: str, status: str, value: float = 91.5, units: str = "%", info: str = "",
          changed: int = 1_799_990_000, silenced: bool = False) -> dict[str, Any]:
    return {"id": 1, "name": name, "chart": chart, "family": "x", "active": True, "disabled": False,
            "silenced": silenced, "status": status, "units": units, "value": value, "info": info or name,
            "last_status_change": changed}


class FakeNetdata(FakeBase):
    def __init__(self, token: str | None = None) -> None:
        super().__init__()
        self.token = token  # None: no authentication, like a plain LAN agent
        self.hosts: dict[str, dict[str, Any]] = {"node1": {}}  # hostname -> {"chart.name": alarm}
        self.default_host = "node1"
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        parts = request.path.strip("/").split("/")
        host = self.default_host
        if parts[:1] == ["host"] and len(parts) > 1:
            host, parts = parts[1], parts[2:]
            if host not in self.hosts:
                return web.Response(status=404, text="no such host")
        if parts == ["api", "v1", "alarms"]:
            return web.json_response({"hostname": host, "status": True, "now": 1_800_000_000, "alarms": self.hosts[host]})
        if parts == ["api", "v1", "info"]:
            return web.json_response({"version": "v1.99.0-synthetic", "mirrored_hosts": list(self.hosts)})
        return web.json_response({"error": "not found"}, status=404)
