"""Fake TrueNAS REST API v2.0 (synthetic data, GET only, Bearer API key)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TIB = 1024 ** 4


def disk(name: str, status: str = "ONLINE", **stats: int) -> dict[str, Any]:
    return {"type": "DISK", "disk": name, "status": status, "children": [],
            "stats": {"read_errors": 0, "write_errors": 0, "checksum_errors": 0, **stats}}


class FakeTruenas(FakeBase):
    def __init__(self, key: str | None = "synthetic-truenas-key-0001") -> None:
        super().__init__()
        self.key = key
        self.alerts: list[dict[str, Any]] = []
        self.pools: list[dict[str, Any]] = [
            {"name": "tank", "status": "ONLINE", "healthy": True, "size": 10 * TIB, "allocated": 4 * TIB,
             "scan": {"function": "SCRUB", "state": "FINISHED", "errors": 0, "end_time": {"$date": 1_799_000_000_000}},
             "topology": {"data": [{"type": "MIRROR", "status": "ONLINE", "children": [disk("sda"), disk("sdb")]}],
                          "cache": [], "log": []}}]
        self.replication: list[dict[str, Any]] | None = [
            {"id": 1, "name": "tank to backup", "enabled": True,
             "state": {"state": "FINISHED", "datetime": {"$date": 1_799_990_000_000}}}]
        self.snapshots: list[dict[str, Any]] | None = [
            {"id": 3, "dataset": "tank/data", "enabled": True, "state": {"state": "FINISHED"}}]
        self.raw: str | None = None
        self.status_override: int | None = None

    @staticmethod
    def alert(uid: str, level: str, text: str, dismissed: bool = False) -> dict[str, Any]:
        return {"uuid": uid, "klass": "Synthetic", "level": level, "formatted": text, "dismissed": dismissed,
                "datetime": {"$date": 1_799_999_000_000}}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("Authorization") != f"Bearer {self.key}":
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        table = {"/api/v2.0/alert/list": self.alerts, "/api/v2.0/pool": self.pools,
                 "/api/v2.0/replication": self.replication, "/api/v2.0/pool/snapshottask": self.snapshots}
        data = table.get(request.path)
        if data is None:
            return web.Response(status=404)
        return web.json_response(data)
