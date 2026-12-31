"""A fake Icinga 2 API: object queries, status/CIB and the /v1/events stream (synthetic data: fixtures/icinga.json).

Permissions follow the documented ApiUser: only the listed endpoints may be used; anything else, and any
request that is not a GET (the event subscription excepted), is recorded in ``violations``.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "icinga.json"
ALLOWED_GET = {"/v1/objects/hosts", "/v1/objects/services", "/v1/status/CIB", "/v1/status/IcingaApplication",
               "/v1/status/ApiListener", "/v1/objects/comments", "/v1/objects/downtimes", "/v1/objects/dependencies"}


# attributes each object type has (a subset of Icinga 2's): anything else in attrs= gets an error row per object
_FIELDS = {
    "host": {"name", "display_name", "state", "state_type", "last_state_change", "acknowledgement", "downtime_depth",
             "last_check_result", "acknowledgement_expiry", "flapping"},
    "service": {"name", "display_name", "state", "state_type", "last_state_change", "acknowledgement", "downtime_depth",
                "last_check_result", "host_name", "acknowledgement_expiry", "flapping"},
}

class FakeIcinga(FakeBase):
    def __init__(self, user: str = "ttywall-ro", password: str = "synthetic-icinga-pass-0001") -> None:
        super().__init__()
        self.user, self.password = user, password
        data = json.loads(FIXTURE.read_text())
        self.hosts: dict[str, dict[str, Any]] = data["hosts"]
        self.services: dict[str, dict[str, Any]] = data["services"]
        self.streams: list[asyncio.Queue] = []
        self.stream_requests: list[dict[str, Any]] = []
        self.refuse_stream = False  # answer the subscription with 503
        self.stream_status = 200
        self.raw: str | None = None
        self.status_override: int | None = None
        self.refused: dict[str, int] = {}  # path -> status for a read the ApiUser may not do
        self.comments: list[dict[str, Any]] = []
        self.downtime_rows: list[dict[str, Any]] = []
        self.dependencies: list[dict[str, Any]] = []
        self.late = {"host": 0, "service": 0}
        self.notifications = True
        self.endpoints = (0, 0, [])  # total, connected, names not connected

    def depends(self, child: tuple[str, str | None], parent: tuple[str, str | None]) -> None:
        row = {}
        for word, (host, svc) in (("child", child), ("parent", parent)):
            row[f"{word}_host_name"], row[f"{word}_service_name"] = host, svc or ""
        self.dependencies.append(row)

    def allowed(self, method: str, path: str) -> bool:
        return (method == "GET" and path in ALLOWED_GET) or (method == "POST" and path == "/v1/events")

    # -- test controls --
    def _obj(self, host: str, svc: str | None) -> dict[str, Any]:
        return self.services[f"{host}!{svc}"] if svc else self.hosts[host]

    def set_state(self, host: str, svc: str | None, state: int, hard: bool = True, output: str = "", event: bool = True) -> None:
        o = self._obj(host, svc)
        changed = o["state"] != state
        o.update(state=state, state_type=1 if hard else 0, output=output or o["output"])
        if changed:
            o["last_state_change"] = time.time()
        if event:
            ev = {"type": "StateChange", "timestamp": time.time(), "host": host, "state": state,
                  "state_type": 1 if hard else 0, "check_result": {"output": o["output"]},
                  "downtime_depth": o["downtime_depth"], "acknowledgement": bool(o["acknowledgement"])}
            if svc:
                ev["service"] = svc
            self.emit(ev)

    def ack(self, host: str, svc: str | None, on: bool = True) -> None:
        self._obj(host, svc)["acknowledgement"] = 1 if on else 0
        ev = {"type": "AcknowledgementSet" if on else "AcknowledgementCleared", "timestamp": time.time(), "host": host}
        if svc:
            ev["service"] = svc
        self.emit(ev)

    def downtime(self, host: str, svc: str | None, on: bool = True) -> None:
        self._obj(host, svc)["downtime_depth"] = 1 if on else 0
        dt = {"host_name": host, **({"service_name": svc} if svc else {})}
        self.emit({"type": "DowntimeStarted" if on else "DowntimeRemoved", "timestamp": time.time(), "downtime": dt})

    def emit(self, ev: dict[str, Any]) -> None:
        for q in self.streams:
            q.put_nowait(json.dumps(ev))

    def drop_streams(self) -> None:
        for q in self.streams:
            q.put_nowait(None)

    async def stop(self) -> None:
        self.drop_streams()
        await super().stop()

    # -- serving --
    def _authorized(self, request: web.Request) -> bool:
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        return request.headers.get("Authorization") == want

    def _cib(self) -> dict[str, int]:
        c = {"num_hosts_up": 0, "num_hosts_down": 0, "num_services_ok": 0, "num_services_warning": 0,
             "num_services_critical": 0, "num_services_unknown": 0}
        for h in self.hosts.values():
            c["num_hosts_up" if h["state"] == 0 else "num_hosts_down"] += 1
        names = {0: "ok", 1: "warning", 2: "critical", 3: "unknown"}
        for s in self.services.values():
            c[f"num_services_{names[s['state']]}"] += 1
        return c

    def _rows(self, kind: str) -> list[dict[str, Any]]:
        out = []
        for name, o in (self.hosts if kind == "host" else self.services).items():
            if o["state"] == 0:
                continue  # the plugin's filter is state != 0
            attrs = {k: o[k] for k in ("state", "state_type", "last_state_change", "acknowledgement", "downtime_depth")}
            attrs["last_check_result"] = {"output": o["output"]}
            attrs["name"] = name
            attrs["acknowledgement_expiry"] = o.get("acknowledgement_expiry", 0)
            attrs["flapping"] = o.get("flapping", False)
            if kind == "service":
                attrs["host_name"] = name.partition("!")[0]
            out.append({"name": name, "type": kind.capitalize(), "attrs": attrs})
        return copy.deepcopy(out)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": 401, "status": "Unauthorized"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None and request.path != "/v1/events":
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/v1/events":
            return await self._events(request)
        if request.path in self.refused:
            return web.json_response({"error": self.refused[request.path]}, status=self.refused[request.path])
        if request.path == "/v1/status/IcingaApplication":
            app = {"enable_notifications": self.notifications, "enable_host_checks": True, "enable_service_checks": True}
            return web.json_response({"results": [{"name": "IcingaApplication",
                                                   "status": {"icingaapplication": {"app": app}}}]})
        if request.path == "/v1/status/ApiListener":
            total, up, missing = self.endpoints
            api = {"num_endpoints": total, "num_conn_endpoints": up, "not_conn_endpoints": missing}
            return web.json_response({"results": [{"name": "ApiListener", "status": {"api": api}}]})
        lists = {"/v1/objects/comments": self.comments, "/v1/objects/downtimes": self.downtime_rows,
                 "/v1/objects/dependencies": self.dependencies}
        if request.path in lists:
            rows = [{"name": str(n), "attrs": a} for n, a in enumerate(lists[request.path])]
            if not rows and "filter" in request.query:
                return web.json_response({"error": 404, "status": "No objects found."}, status=404)
            return web.json_response({"results": copy.deepcopy(rows)})
        if "next_update" in request.query.get("filter", ""):
            kind = "host" if request.path.endswith("hosts") else "service"
            if not self.late[kind]:
                return web.json_response({"error": 404, "status": "No objects found."}, status=404)
            return web.json_response({"results": [{"name": f"late{n}", "attrs": {"name": f"late{n}"}}
                                                  for n in range(self.late[kind])]})
        if request.path in ("/v1/objects/hosts", "/v1/objects/services"):
            rows = self._rows("host" if request.path.endswith("hosts") else "service")
            if "+" in request.query_string.split("filter=", 1)[-1] and "filter=" in request.query_string:
                rows = []  # like Icinga 2: "+" in a query string is not a space, so such a filter matches nothing
            kind = "host" if request.path.endswith("hosts") else "service"
            bad = [a for a in request.query.getall("attrs", []) if a not in _FIELDS[kind]]
            if bad and rows:
                # what Icinga 2 really does with an attribute the type does not have: one error row per object
                rows = [{"code": 400, "name": r["name"], "status": f"Invalid field specified: {bad[0]}",
                         "type": r["type"]} for r in rows]
            if not rows and "filter" in request.query:
                # what Icinga 2 really answers when a filter matches nothing
                return web.json_response({"error": 404, "status": "No objects found."}, status=404)
            return web.json_response({"results": rows})
        if request.path == "/v1/status/CIB":
            return web.json_response({"results": [{"name": "CIB", "status": self._cib(), "perfdata": []}]})
        return web.json_response({"error": 404}, status=404)

    async def _events(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.stream_requests.append(body)
        if self.refuse_stream:
            return web.Response(status=503)
        if self.stream_status != 200:
            return web.Response(status=self.stream_status)
        resp = web.StreamResponse(headers={"Content-Type": "application/json"})
        await resp.prepare(request)
        q: asyncio.Queue = asyncio.Queue()
        self.streams.append(q)
        try:
            while True:
                line = await q.get()
                if line is None:
                    break
                await resp.write(line.encode() + b"\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.streams.remove(q)
        return resp
