"""Fake Unraid GraphQL API (synthetic data). GraphQL is POST-only: the fake answers only a plain ``query`` and records
every other document (mutation, subscription) as a violation."""

from __future__ import annotations

import json
import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

GB = 1024 * 1024  # kilobytes


def disk(name: str, status: str = "DISK_OK", type_: str = "DATA", **kw: Any) -> dict[str, Any]:
    return {"name": name, "device": name, "type": type_, "status": status, "temp": 35, "numErrors": 0,
            "fsSize": str(1000 * GB), "fsFree": str(600 * GB), "fsUsed": str(400 * GB), "isSpinning": True, **kw}


class FakeUnraid(FakeBase):
    def __init__(self, key: str | None = "synthetic-unraid-key-0001") -> None:
        super().__init__()
        self.key = key
        self.documents: list[str] = []
        self.array: dict[str, Any] = {
            "state": "STARTED",
            "capacity": {"kilobytes": {"free": str(2000 * GB), "used": str(1000 * GB), "total": str(3000 * GB)}},
            "parityCheckStatus": {"status": "COMPLETED", "errors": 0, "progress": 100, "running": False,
                                  "paused": False, "correcting": False},
            "disks": [disk("disk1"), disk("disk2"), {**disk("x", "DISK_NP"), "name": None, "device": None}],
            "parities": [disk("parity", type_="PARITY", fsSize=None, fsFree=None, fsUsed=None)],
            "caches": [disk("cache", type_="CACHE", fsUsed=str(200 * GB), fsFree=str(800 * GB))]}
        self.raw: str | None = None
        self.errors: list[dict[str, Any]] | None = None
        self.status_override: int | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "POST" and path == "/graphql"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("x-api-key") != self.key:
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        body = json.loads(await request.text() or "{}")
        doc = str(body.get("query") or "")
        self.documents.append(doc)
        if doc.lstrip().split(" ", 1)[0] != "query" or re.search(r"\b(mutation|subscription)\b", doc):
            self.violations.append((request.method, "document:" + doc[:30]))
            return web.json_response({"errors": [{"message": "not allowed"}]})
        if self.errors is not None:
            return web.json_response({"errors": self.errors, "data": None})
        return web.json_response({"data": {"array": self.array}})
