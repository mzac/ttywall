"""A fake Proxmox VE API (synthetic data). Only GET, only the paths the plugin may use; token in the Authorization header."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = 1_800_000_000


def guest(vmid: int, name: str, status: str = "running", node: str = "node1", kind: str = "qemu", **kw: Any) -> dict[str, Any]:
    return {"id": f"{kind}/{vmid}", "type": kind, "vmid": vmid, "name": name, "node": node, "status": status,
            "cpu": 0.05, "maxcpu": 2, "mem": 1 << 30, "maxmem": 2 << 30, "uptime": 86400 if status == "running" else 0, **kw}


def storage(name: str, node: str, used: int, size: int = 100 << 30, shared: int = 0, status: str = "available") -> dict[str, Any]:
    return {"id": f"storage/{node}/{name}", "type": "storage", "storage": name, "node": node, "status": status,
            "disk": used, "maxdisk": size, "shared": shared, "plugintype": "dir"}


def task(node: str, status: str, start: int, end: int | None = None) -> dict[str, Any]:
    return {"upid": f"UPID:{node}:0001:vzdump", "type": "vzdump", "node": node, "starttime": start,
            "endtime": start + 600 if end is None else end, "status": status, "user": "root@pam"}


class FakeProxmox(FakeBase):
    def __init__(self, token: str = "ttywall@pve!wall", secret: str = "synthetic-pve-secret-0001") -> None:
        super().__init__()
        self.token, self.secret = token, secret
        self.cluster_status: list[dict[str, Any]] = [
            {"type": "cluster", "name": "lab", "nodes": 2, "quorate": 1, "version": 3, "id": "cluster"},
            {"type": "node", "name": "node1", "online": 1, "local": 1, "id": "node/node1"},
            {"type": "node", "name": "node2", "online": 1, "local": 0, "id": "node/node2"}]
        self.resources: list[dict[str, Any]] = [
            {"id": "node/node1", "type": "node", "node": "node1", "status": "online", "cpu": 0.12, "maxcpu": 8,
             "mem": 8 << 30, "maxmem": 32 << 30, "uptime": 864000},
            {"id": "node/node2", "type": "node", "node": "node2", "status": "online", "cpu": 0.3, "maxcpu": 8,
             "mem": 16 << 30, "maxmem": 32 << 30, "uptime": 432000},
            guest(100, "web", node="node1"), guest(101, "db", node="node2"), guest(200, "dns", node="node1", kind="lxc"),
            guest(900, "template", "stopped", template=1),
            storage("local", "node1", 20 << 30), storage("local", "node2", 30 << 30),
            storage("san", "node1", 50 << 30, shared=1), storage("san", "node2", 50 << 30, shared=1)]
        self.ha: list[dict[str, Any]] = [
            {"id": "quorum", "type": "quorum", "node": "node1", "quorate": 1, "status": "OK"},
            {"id": "service:vm:100", "type": "service", "sid": "vm:100", "state": "started", "request_state": "started",
             "node": "node1", "status": "vm:100, node1, started"}]
        self.tasks: list[dict[str, Any]] = [task("node1", "OK", NOW - 80000), task("node2", "OK", NOW - 79000)]
        self.replication: dict[str, list[dict[str, Any]]] = {"node1": [], "node2": []}
        self.raw: str | None = None
        self.status_override: int | None = None
        self.no_ha = False
        self.onboot: dict[int, int] = {}  # vmid -> onboot flag in the guest config
        self.config_requests: list[str] = []
        self.apt: dict[str, Any] = {}  # node -> apt/versions answer

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/api2/json/") and any(
            re.fullmatch(p, path[len("/api2/json"):]) for p in (
                r"/cluster/status", r"/cluster/resources", r"/cluster/ha/status/current", r"/cluster/tasks",
                r"/nodes/[A-Za-z0-9._-]+/replication", r"/version", r"/nodes/[A-Za-z0-9._-]+/apt/versions",
                r"/nodes/[A-Za-z0-9._-]+/(qemu|lxc)/[0-9]+/config"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"PVEAPIToken={self.token}={self.secret}":
            return web.Response(status=401, text="no ticket")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        p = request.path.removeprefix("/api2/json")
        if p == "/cluster/ha/status/current" and self.no_ha:
            return web.Response(status=500, text="HA not configured")
        table: dict[str, Any] = {"/cluster/status": self.cluster_status, "/cluster/resources": self.resources,
                                 "/cluster/ha/status/current": self.ha, "/cluster/tasks": self.tasks,
                                 "/version": {"version": "8.2.4", "release": "8.2"}}
        m = re.fullmatch(r"/nodes/([A-Za-z0-9._-]+)/replication", p)
        if m:
            table[p] = self.replication.get(m.group(1), [])
        m = re.fullmatch(r"/nodes/([A-Za-z0-9._-]+)/(?:qemu|lxc)/([0-9]+)/config", p)
        if m:
            self.config_requests.append(p)
            table[p] = {"onboot": self.onboot[int(m.group(2))]} if int(m.group(2)) in self.onboot else {"name": "x"}
        m = re.fullmatch(r"/nodes/([A-Za-z0-9._-]+)/apt/versions", p)
        if m:
            if m.group(1) not in self.apt:
                return web.json_response({"errors": "forbidden"}, status=403)
            table[p] = self.apt[m.group(1)]
        if p in table:
            return web.json_response({"data": table[p]})
        return web.json_response({"errors": "not found"}, status=404)
