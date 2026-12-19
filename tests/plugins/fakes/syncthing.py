"""A fake Syncthing REST API (synthetic data only). Only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

ME = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH"
PEER1 = "1111111-2222222-3333333-4444444-5555555-6666666-7777777-8888888"
PEER2 = "9999999-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"


def db(state: str = "idle", need_files: int = 0, need_bytes: int = 0, errors: int = 0) -> dict[str, Any]:
    return {"state": state, "needFiles": need_files, "needBytes": need_bytes, "errors": errors, "pullErrors": 0,
            "globalBytes": 5_000_000, "globalFiles": 120, "inSyncBytes": 5_000_000 - need_bytes}


class FakeSyncthing(FakeBase):
    def __init__(self, key: str | None = None) -> None:
        super().__init__()
        self.key = key
        self.folders: list[dict[str, Any]] = [{"id": "docs-1", "label": "Documents", "paused": False}]
        self.dbs: dict[str, dict[str, Any]] = {"docs-1": db()}
        self.devices: list[dict[str, Any]] = [{"deviceID": ME, "name": "node1", "paused": False},
                                              {"deviceID": PEER1, "name": "node2", "paused": False}]
        self.connections: dict[str, dict[str, Any]] = {PEER1: {"connected": True, "paused": False, "address": "192.0.2.7:22000",
                                                              "inBytesTotal": 1000, "outBytesTotal": 500}}
        self.total = {"inBytesTotal": 1000, "outBytesTotal": 500}
        self.stats: dict[str, dict[str, Any]] = {PEER1: {"lastSeen": "2027-01-15T07:59:00Z"}}
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("X-API-Key") != self.key:
            return web.Response(status=403, text="CSRF Error")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        p = request.path
        if p == "/rest/config/folders":
            return web.json_response(self.folders)
        if p == "/rest/config/devices":
            return web.json_response(self.devices)
        if p == "/rest/system/status":
            return web.json_response({"myID": ME, "uptime": 86400})
        if p == "/rest/system/connections":
            return web.json_response({"connections": self.connections, "total": self.total})
        if p == "/rest/stats/device":
            return web.json_response(self.stats)
        if p == "/rest/db/status":
            d = self.dbs.get(request.query.get("folder", ""))
            return web.json_response(d) if d is not None else web.json_response({"error": "no such folder"}, status=404)
        return web.json_response({"error": "not found"}, status=404)
