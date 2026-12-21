"""A fake Nextcloud serverinfo API (synthetic data only). Only GET is allowed."""

from __future__ import annotations

import base64
import copy
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

PATH = "/ocs/v2.php/apps/serverinfo/api/v1/info"


def info() -> dict[str, Any]:
    return {"nextcloud": {
        "system": {"version": "30.0.4.1", "freespace": 500 * 1024 ** 3, "cpuload": [0.4, 0.3, 0.2],
                   "mem_total": 8 * 1024 ** 2, "mem_free": 3 * 1024 ** 2, "swap_total": 2 * 1024 ** 2,
                   "swap_free": 2 * 1024 ** 2, "apps": {"num_installed": 40, "num_updates_available": 0}},
        "storage": {"num_users": 12, "num_files": 123456, "num_storages": 20},
        "shares": {"num_shares": 7}},
        "server": {"webserver": "nginx/1.27", "php": {"version": "8.3.1"},
                   "database": {"type": "mysql", "version": "10.11", "size": 300 * 1024 ** 2}},
        "activeUsers": {"last5minutes": 2, "last1hour": 5, "last24hours": 9}}


class FakeNextcloud(FakeBase):
    def __init__(self, token: str | None = None, basic: tuple[str, str] | None = None) -> None:
        super().__init__()
        self.token, self.basic = token, basic
        self.data: dict[str, Any] = info()
        self.raw: str | None = None
        self.status_override: int | None = None
        self.headers: list[dict[str, str]] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.headers.append(dict(request.headers))
        ok = True
        if self.token is not None or self.basic is not None:
            ok = request.headers.get("NC-Token") == self.token if self.token is not None else False
            if self.basic is not None and not ok:
                want = "Basic " + base64.b64encode(":".join(self.basic).encode()).decode()
                ok = request.headers.get("Authorization") == want
        if not ok:
            return web.json_response({"ocs": {"meta": {"status": "failure", "statuscode": 997}, "data": []}}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path != PATH or request.headers.get("OCS-APIRequest") != "true":
            return web.json_response({"error": "not found"}, status=404)
        data = copy.deepcopy(self.data)
        system = data.get("nextcloud", {}).get("system", {})
        # Like serverinfo since Nextcloud 25: apps and update info only when asked for (both skipped by default).
        if request.query.get("skipApps", "true") != "false":
            system.pop("apps", None)
        if request.query.get("skipUpdate", "true") != "false" and isinstance(system.get("update"), dict):
            system["update"] = {"lastupdatedat": system["update"].get("lastupdatedat", 0)}
        return web.json_response({"ocs": {"meta": {"status": "ok", "statuscode": 200}, "data": data}})
