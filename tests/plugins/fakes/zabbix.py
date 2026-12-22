"""A fake Zabbix JSON-RPC endpoint (synthetic data: fixtures/zabbix.json). Records every method it is asked."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "zabbix.json"
READ_METHODS = {"apiinfo.version", "user.login", "problem.get", "trigger.get", "host.get", "hostgroup.get",
                "maintenance.get"}


class FakeZabbix(FakeBase):
    def __init__(self, token: str = "synthetic-zbx-token-0001") -> None:
        super().__init__()
        self.token = token
        self.user, self.password = "viewer", "synthetic-zbx-password-1"
        self.session = "synthetic-zbx-session-0001"
        self.data: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.raw: str | None = None
        self.status_override: int | None = None
        self.methods: list[str] = []
        self.params: dict[str, Any] = {}
        self.seq = 900
        self.maintenances: list[dict[str, str]] = []
        self.no_maintenance_right = False

    def allowed(self, method: str, path: str) -> bool:  # POST to the endpoint is how JSON-RPC reads
        return method == "POST" and path == "/api_jsonrpc.php"

    # -- test controls --
    def problem(self, trigger: str, name: str, severity: int = 4, acked: bool = False, suppressed: bool = False,
                clock: int = 1797500000, tags: list[dict[str, str]] | None = None) -> str:
        self.seq += 1
        self.data["problems"].append({"eventid": str(self.seq), "objectid": trigger, "name": name,
                                      "severity": str(severity), "acknowledged": "1" if acked else "0",
                                      "suppressed": "1" if suppressed else "0", "clock": str(clock),
                                      "tags": tags or []})
        return str(self.seq)

    def resolve(self, eventid: str) -> None:
        self.data["problems"] = [p for p in self.data["problems"] if p["eventid"] != eventid]

    def host(self, hostid: str) -> dict[str, Any]:
        return next(h for h in self.data["hosts"] if h["hostid"] == hostid)

    def _err(self, data: str, code: int = -32602) -> web.Response:
        return web.json_response({"jsonrpc": "2.0", "id": 1, "error": {"code": code, "message": "Invalid params.",
                                                                       "data": data}})

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path != "/api_jsonrpc.php" or request.method != "POST":
            return web.Response(status=404)
        doc = json.loads(await request.text())
        method, params = doc["method"], doc["params"]
        self.methods.append(method)
        self.params[method] = params
        d = self.data
        if method == "apiinfo.version":
            if "Authorization" in request.headers:
                return self._err("The \"apiinfo.version\" method must be called without authorization header.")
            return web.json_response({"jsonrpc": "2.0", "id": 1, "result": d["version"]})
        if method == "user.login":
            if params.get("username") == self.user and params.get("password") == self.password:
                return web.json_response({"jsonrpc": "2.0", "id": 1, "result": self.session})
            return self._err("Incorrect user name or password or account is temporarily blocked.", -32500)
        if request.headers.get("Authorization") not in (f"Bearer {self.token}", f"Bearer {self.session}"):
            return self._err("Not authorized.")
        if method not in READ_METHODS:
            return self._err("not available")
        if method == "maintenance.get":
            if self.no_maintenance_right:
                return self._err("No permissions to call \"maintenance.get\".")
            rows = [m for m in self.maintenances if m["maintenanceid"] in params["maintenanceids"]]
            return web.json_response({"jsonrpc": "2.0", "id": 1, "result": copy.deepcopy(rows)})
        if method == "hostgroup.get":
            return web.json_response({"jsonrpc": "2.0", "id": 1, "result": copy.deepcopy(d["groups"])})
        if method == "host.get":
            rows = [h for h in d["hosts"] if not params.get("groupids") or set(h["groups"]) & set(params["groupids"])]
            return web.json_response({"jsonrpc": "2.0", "id": 1, "result": [
                {k: v for k, v in h.items() if k != "groups"} for h in copy.deepcopy(rows)]})
        if method == "trigger.get":
            rows = [t for t in d["triggers"] if t["triggerid"] in params["triggerids"]]
            return web.json_response({"jsonrpc": "2.0", "id": 1, "result": copy.deepcopy(rows)})
        # problem.get: honours severities, groupids, suppressed=False, limit
        by_trigger = {t["triggerid"]: t for t in d["triggers"]}
        rows = []
        for p in d["problems"]:
            if int(p["severity"]) not in params.get("severities", range(6)):
                continue
            if params.get("suppressed") is False and p["suppressed"] == "1":
                continue
            if params.get("groupids"):
                hid = by_trigger[p["objectid"]]["hosts"][0]["hostid"]
                if not set(self.host(hid)["groups"]) & set(params["groupids"]):
                    continue
            if params.get("tags") and not any(
                    any(t["tag"] == f["tag"] and (f["operator"] == 4 or t["value"] == f["value"]
                                                  or (f["operator"] == 0 and f["value"] in t["value"]))
                        for t in p["tags"]) for f in params["tags"]):
                continue
            rows.append(copy.deepcopy(p))
        rows.sort(key=lambda p: -int(p["eventid"]))
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": rows[: params.get("limit", 1000)]})
