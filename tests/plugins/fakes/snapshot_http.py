"""A fake endpoint answering snapshot JSON. Synthetic data; only GET is allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

GOOD: dict[str, Any] = {
    "items": [
        {"key": "disk/node1", "title": "node1 disk", "severity": "warn", "detail": "91% full", "labels": {"host": "node1"}},
        {"key": "disk/node2", "title": "node2 disk", "severity": "ok", "detail": "40% full", "labels": {"host": "node2"}},
        {"key": "job/backup", "title": "backup", "severity": "crit", "detail": "last run 3 d ago", "labels": {"host": "node1"}},
        {"key": "job/sync", "title": "sync", "severity": "info", "detail": "running", "upstream_ack": True},
    ],
    "facts": {"disks": 2, "load": [0.5, 0.7, 0.6], "state": "degraded"},
}


class FakeSnapshotHttp(FakeBase):
    def __init__(self, token: str = "synthetic-snap-token-0001") -> None:
        super().__init__()
        self.token = token
        self.doc: Any = GOOD
        self.raw: str | None = None
        self.status = 200

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.status != 200:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        return web.json_response(self.doc)
