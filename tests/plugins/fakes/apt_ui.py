"""A fake apt-ui (synthetic data). Only GET is allowed; the token is a bearer header."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

CHECKED = "2027-01-15T06:00:00Z"


def server(n: int, name: str, pending: int = 0, security: int = 0, **extra: Any) -> dict[str, Any]:
    s = {"id": n, "name": name, "hostname": f"192.0.2.{n}", "enabled": True, "reachable": True, "status": "success",
         "packages_available": pending, "security_packages": security, "reboot_required": False,
         "last_check": CHECKED}
    s.update(extra)
    return s


class FakeAptUi(FakeBase):
    def __init__(self, token: str = "aptui_synthetic-token-0001") -> None:
        super().__init__()
        self.token = token
        self.servers = [server(1, "node1", 12, 3), server(2, "node2", 4, reboot_required=True), server(3, "node3")]
        self.cves: dict[str, Any] = {"open_total": 9, "critical": 1, "high": 4, "fixed_last_7d": 6,
                                     "median_mttr_hours": 30.5, "mttr_sample_size": 6}
        self.points = [{"recorded_at": f"2027-01-{d:02d}T06:00:00Z", "total_servers": 3, "up_to_date": 1,
                        "updates_available": 2, "security_servers": 1, "errors": 0, "reboot_required": 1,
                        "pending_packages_total": 10 + d, "security_packages_total": d % 5,
                        "pct_up_to_date": 33.3} for d in range(1, 15)]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.denied: dict[str, int] = {}  # path -> HTTP status

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"detail": "Invalid API token"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        p = request.path
        if p in self.denied:
            return web.json_response({"detail": "no"}, status=self.denied[p])
        if self.raw is not None and p == "/api/v1/servers":
            return web.Response(text=self.raw, content_type="application/json")
        if p == "/api/v1/servers":
            return web.json_response({"servers": self.servers})
        if p == "/api/security/summary":
            return web.json_response(self.cves)
        if p == "/api/stats/trend":
            return web.json_response({"points": self.points})
        return web.json_response({"detail": "Not Found"}, status=404)
