"""A fake Checkmk REST API (2.2+): version, host and service collections with a livestatus query (synthetic data).

Only GET on the documented paths is allowed; anything else lands in ``violations``. Authentication is
``Authorization: Bearer <user> <secret>``.
"""

from __future__ import annotations

import json
import time
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

API = "/mysite/check_mk/api/1.0"
ALLOWED_GET = {f"{API}/version", f"{API}/domain-types/host/collections/all",
               f"{API}/domain-types/service/collections/all"}
HOST_COLUMNS = {"name", "state", "state_type", "last_state_change", "acknowledged", "scheduled_downtime_depth",
                "plugin_output", "labels", "filename"}
SERVICE_COLUMNS = {"host_name", "description", "state", "state_type", "last_state_change", "acknowledged",
                   "scheduled_downtime_depth", "host_scheduled_downtime_depth", "plugin_output", "labels",
                   "host_labels", "host_filename"}


def _obj(state: int = 0, output: str = "OK") -> dict[str, Any]:
    return {"state": state, "state_type": 1, "last_state_change": 1796000000, "acknowledged": 0,
            "scheduled_downtime_depth": 0, "host_scheduled_downtime_depth": 0, "plugin_output": output, "labels": {}}


class FakeCheckmk(FakeBase):
    def __init__(self, user: str = "ttywall-ro", secret: str = "synthetic-checkmk-secret-0001") -> None:
        super().__init__()
        self.user, self.secret = user, secret
        self.hosts = {n: _obj(0, "PING OK") for n in ("core1.example.com", "nas1.example.com", "web1.example.com")}
        for n, folder in (("core1.example.com", "/wato/network/hosts.mk"), ("nas1.example.com", "/wato/storage/hosts.mk"),
                          ("web1.example.com", "/wato/servers/linux/hosts.mk")):
            self.hosts[n]["filename"] = folder
        self.services = {("nas1.example.com", "Filesystem /volume1"): _obj(0, "OK - 40% used"),
                         ("web1.example.com", "HTTP"): _obj(0, "HTTP OK: 200"),
                         ("web1.example.com", "CPU load"): _obj(0, "OK - 15 min load 0.1")}
        self.raw: str | None = None
        self.status_override: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ALLOWED_GET

    def set(self, host: str, svc: str | None, state: int, **kw: Any) -> None:
        o = self.hosts[host] if svc is None else self.services.setdefault((host, svc), _obj(0, "OK"))
        if o["state"] != state:
            o["last_state_change"] = time.time()
        o["state"] = state
        o.update(kw)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        want = f"Bearer {self.user} {self.secret}"
        if request.headers.get("Authorization") != want:
            return web.json_response({"title": "Unauthorized", "status": 401}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == f"{API}/version":
            return web.json_response({"site": "mysite", "versions": {"checkmk": "2.3.0p12"}, "edition": "cre"})
        kind = "host" if request.path.endswith("/host/collections/all") else "service" if request.path.endswith("/service/collections/all") else None
        if kind is None:
            return web.json_response({"title": "Not Found", "status": 404}, status=404)
        cols = request.query.getall("columns", [])
        if not cols or set(cols) - (HOST_COLUMNS if kind == "host" else SERVICE_COLUMNS):
            return web.json_response({"title": "Bad Request", "status": 400, "detail": "unknown column"}, status=400)
        q = json.loads(request.query["query"]) if "query" in request.query else None
        rows = []
        if kind == "host":
            data = [({"name": n, **o}) for n, o in self.hosts.items()]
        else:
            data = [({"host_name": h, "description": d, "host_labels": self.hosts[h]["labels"],
                      "host_filename": self.hosts[h]["filename"], **o}) for (h, d), o in self.services.items()]
        for d in data:
            if q is not None:
                assert q["op"] == "!=" and q["left"] == "state"
                if str(d["state"]) == q["right"]:
                    continue
            rows.append({"domainType": kind, "id": "x", "title": "x", "links": [],
                         "extensions": {c: d[c] for c in cols}})
        return web.json_response({"id": kind, "domainType": kind, "value": rows})
