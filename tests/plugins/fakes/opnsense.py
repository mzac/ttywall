"""A fake OPNsense API (synthetic data). Only GET is allowed; Basic auth with key and secret."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def gw(name: str, status: str = "none", delay: str = "4.2 ms", loss: str = "0.0 %", address: str = "192.0.2.1") -> dict[str, Any]:
    return {"name": name, "address": address, "status": status, "loss": loss, "delay": delay, "stddev": "0.3 ms",
            "monitor": address, "status_translated": "Online"}


class FakeOpnsense(FakeBase):
    def __init__(self, key: str = "synthetic-key-0001", secret: str = "synthetic-secret-0001") -> None:
        super().__init__()
        self.key, self.secret = key, secret
        self.gateways: Any = {"items": [gw("WAN_GW"), gw("WAN2_GW", address="198.51.100.1", delay="20.0 ms")],
                              "status": "ok"}
        self.firmware: Any = {"status": "none", "status_msg": "There are no updates available.", "needs_reboot": "0",
                              "upgrade_packages": [], "new_packages": [], "product": {"product_version": "24.7.1"}}
        self.interfaces: Any = {"rows": [
            {"identifier": "wan", "device": "igb0", "description": "WAN", "status": "up"},
            {"identifier": "lan", "device": "igb1", "description": "LAN", "status": "up"},
            {"identifier": "opt1", "device": "igb2", "description": "GUEST", "status": "no carrier"}]}
        self.services: Any = {"rows": [
            {"id": "unbound", "name": "unbound", "description": "Unbound DNS", "running": 1, "locked": 0},
            {"id": "dhcpd", "name": "dhcpd", "description": "DHCPv4", "running": 1, "locked": 0},
            {"id": "openvpn", "name": "openvpn", "description": "OpenVPN", "running": 0, "locked": 0}],
            "total": 3}
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        want = "Basic " + base64.b64encode(f"{self.key}:{self.secret}".encode()).decode()
        if request.headers.get("Authorization") != want:
            return web.json_response({"status": 401, "message": "Authentication Failed"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        table = {"/api/routes/gateway/status": self.gateways, "/api/core/firmware/status": self.firmware,
                 "/api/interfaces/overview/interfacesInfo": self.interfaces, "/api/core/service/search": self.services}
        if request.path in table:
            return web.json_response(table[request.path])
        return web.json_response({"status": 404}, status=404)
