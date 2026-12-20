"""Fake Proxmox Backup Server API (synthetic data, GET only): datastore usage, backup groups, task list."""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN_ID = "wall@pbs!ttywall"
TOKEN_SECRET = "00000000-synthetic-pbs-secret"
GB = 1024 ** 3


class FakePbs(FakeBase):
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        super().__init__()
        self.now = now
        self.usage: list[dict[str, Any]] = [
            {"store": "main", "total": 1000 * GB, "used": 500 * GB, "avail": 500 * GB},
            {"store": "offsite", "total": 2000 * GB, "used": 400 * GB, "avail": 1600 * GB}]
        h = 3600
        self.groups: dict[str, list[dict[str, Any]]] = {
            "main": [{"backup-type": "vm", "backup-id": "100", "last-backup": now - 3 * h, "backup-count": 9},
                     {"backup-type": "ct", "backup-id": "200", "last-backup": now - 5 * h, "backup-count": 9},
                     {"backup-type": "host", "backup-id": "node1", "last-backup": now - 20 * h, "backup-count": 4}],
            "offsite": [{"backup-type": "vm", "backup-id": "100", "last-backup": now - 10 * h, "backup-count": 3}]}
        self.tasks: list[dict[str, Any]] = [
            {"upid": "UPID:node1:1", "worker_type": "garbage_collection", "worker_id": "main",
             "starttime": now - 20 * h, "endtime": now - 20 * h + 60, "status": "OK"},
            {"upid": "UPID:node1:2", "worker_type": "verificationjob", "worker_id": "main:daily",
             "starttime": now - 10 * h, "endtime": now - 10 * h + 600, "status": "OK"},
            {"upid": "UPID:node1:3", "worker_type": "backup", "worker_id": "main:vm/100",
             "starttime": now - 3 * h, "endtime": now - 3 * h + 90, "status": "OK"},
            {"upid": "UPID:node1:4", "worker_type": "reader", "worker_id": "main:vm/100",
             "starttime": now - 2 * h, "endtime": now - 2 * h + 5, "status": "connection error"}]
        self.raw: str | None = None
        self.status_override: int | None = None
        self.hidden: set[str] = set()
        # groups in namespaces below the root: (store, namespace) -> groups; None = a server without namespaces
        self.ns_groups: dict[tuple[str, str], list[dict[str, Any]]] | None = {}

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in ("/api2/json/status/datastore-usage", "/api2/json/nodes/localhost/tasks")
                                    or re.fullmatch(r"/api2/json/admin/datastore/[\w.-]+/(groups|namespace)", path)
                                    is not None)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"PBSAPIToken={TOKEN_ID}:{TOKEN_SECRET}":
            return web.Response(status=401, text="authentication failed")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw)
        path = request.path[len("/api2/json"):]
        if path == "/status/datastore-usage":
            return web.json_response({"data": self.usage})
        if path == "/nodes/localhost/tasks":
            since = float(request.query.get("since", 0))
            rows = sorted((t for t in self.tasks if t["starttime"] >= since), key=lambda t: -t["starttime"])
            return web.json_response({"data": rows[: int(request.query.get("limit", 50))], "total": len(rows)})
        m = re.fullmatch(r"/admin/datastore/([\w.-]+)/namespace", path)
        if m and self.ns_groups is not None and m.group(1) not in self.hidden:
            below = sorted({ns for st, ns in self.ns_groups if st == m.group(1)})
            return web.json_response({"data": [{"ns": ""}] + [{"ns": ns} for ns in below]})
        if m:
            return web.json_response({"errors": "no such method"}, status=404)
        m = re.fullmatch(r"/admin/datastore/([\w.-]+)/groups", path)
        if m and m.group(1) not in self.hidden:
            ns = request.query.get("ns", "")
            if ns:
                return web.json_response({"data": (self.ns_groups or {}).get((m.group(1), ns), [])})
            return web.json_response({"data": self.groups.get(m.group(1), [])})
        return web.json_response({"data": None}, status=404)
