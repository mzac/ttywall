"""A fake Glances REST API (synthetic data). Only GET is allowed."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def alert(typ: str, state: str, begin: int = 1_799_990_000, end: int = -1, avg: float = 88.0, mx: float = 95.0) -> dict[str, Any]:
    return {"begin": begin, "end": end, "state": state, "type": typ, "max": mx, "avg": avg, "min": 70.0, "sum": 500.0,
            "count": 6, "top": [], "desc": ""}


class FakeGlances(FakeBase):
    def __init__(self, user: str | None = None, password: str = "synthetic-glances-pw-0001") -> None:
        super().__init__()
        self.user, self.password = user, password  # user None: no authentication
        self.quicklook: dict[str, Any] = {"cpu": 12.5, "mem": 41.0, "swap": 2.0, "load": 9.5, "cpu_name": "Synthetic CPU",
                                          "percpu": [{"cpu_number": 0, "total": 10.0}, {"cpu_number": 1, "total": 15.0}]}
        self.alerts: list[dict[str, Any]] = []
        self.system: dict[str, Any] = {"hostname": "node1", "os_name": "Linux", "hr_name": "Debian 13"}
        self.sensors: list[dict[str, Any]] | None = None  # None: /sensors answers 404 (plugin disabled)
        self.raw: str | None = None
        self.status_override: int | None = None
        self.version = "4"  # "3": serves /api/3 and alerts as Glances 3.x lists

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.user is not None:
            want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            if request.headers.get("Authorization") != want:
                return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        alerts: list[Any] = self.alerts
        if self.version == "3":
            alerts = [[a["begin"], a["end"], a["state"], a["type"], a["max"], a["avg"], a["min"], a["sum"], a["count"],
                       a["top"], a["desc"], "cpu_percent"] for a in self.alerts]
        v = self.version
        table = {f"/api/{v}/quicklook": self.quicklook, f"/api/{v}/alert": alerts, f"/api/{v}/system": self.system}
        if self.sensors is not None:
            table[f"/api/{v}/sensors"] = self.sensors
        if request.path in table:
            return web.json_response(table[request.path])
        return web.json_response({"error": "not found"}, status=404)
