"""A fake RouterOS 7 REST API (synthetic data). Only GET is allowed; every value is a string, as RouterOS sends."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def iface(name: str, running: bool = True, disabled: bool = False, downs: int = 0, typ: str = "ether",
          comment: str = "", rx: int = 0, tx: int = 0) -> dict[str, Any]:
    d = {".id": "*1", "name": name, "type": typ, "running": str(running).lower(), "disabled": str(disabled).lower(),
         "link-downs": str(downs), "rx-byte": str(rx), "tx-byte": str(tx)}
    if comment:
        d["comment"] = comment
    return d


class FakeRouterOS(FakeBase):
    def __init__(self, user: str = "synthetic-ro", password: str = "synthetic-routeros-pw-0001") -> None:
        super().__init__()
        self.user, self.password = user, password
        self.resource: dict[str, Any] = {"cpu-load": "7", "uptime": "1w2d3h4m5s", "version": "7.14.3 (stable)",
                                         "board-name": "RB5009UG+S+", "total-memory": "1073741824",
                                         "free-memory": "644245094"}
        self.health: Any = [{".id": "*1", "name": "temperature", "value": "42", "type": "C"},
                            {".id": "*2", "name": "voltage", "value": "24", "type": "V"}]
        self.interfaces: list[dict[str, Any]] = [iface("ether1", comment="uplink"), iface("ether2"),
                                                 iface("sfp-sfpplus1", typ="ether"), iface("ether8", disabled=True)]
        self.bgp: Any = [{".id": "*1", "name": "peer1", "remote.address": "192.0.2.1", "remote.as": "64500",
                          "established": "true", "uptime": "2d1h"}]
        self.ospf: Any = [{".id": "*1", "router-id": "198.51.100.2", "address": "198.51.100.2", "state": "Full",
                           "interface": "ether2", "instance": "default"}]
        self.leases: Any = [{".id": "*1", "status": "bound"}, {".id": "*2", "status": "bound"},
                            {".id": "*3", "status": "waiting"}]
        self.missing: set[str] = set()  # paths answered with 404 (package not installed)
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        if request.headers.get("Authorization") != want:
            return web.json_response({"error": 401, "message": "Unauthorized"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path in self.missing:
            return web.json_response({"error": 404, "message": "Not Found"}, status=404)
        table = {"/rest/system/resource": self.resource, "/rest/system/health": self.health,
                 "/rest/interface": self.interfaces, "/rest/routing/bgp/session": self.bgp,
                 "/rest/routing/ospf/neighbor": self.ospf, "/rest/ip/dhcp-server/lease": self.leases}
        if request.path in table:
            body = table[request.path]
            prop = request.query.get(".proplist")
            if prop and isinstance(body, list):
                keep = set(prop.split(","))
                body = [{k: v for k, v in r.items() if k in keep} for r in body]
            return web.json_response(body)
        return web.json_response({"error": 404, "message": "Not Found"}, status=404)
