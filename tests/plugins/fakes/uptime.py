"""Fake Uptime Kuma /metrics, Gatus statuses and Healthchecks checks API (synthetic data, GET only)."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeKuma(FakeBase):
    def __init__(self, key: str | None = "synthetic-kuma-key-0001") -> None:
        super().__init__()
        self.key = key
        self.status = {"web": 1, "api": 1, "backup": 1}
        self.cert_days: dict[str, float] = {}
        self.raw: str | None = None
        self.status_override: int | None = None

    def text(self) -> str:
        out = ["# HELP monitor_status Monitor Status (1 = UP, 0 = DOWN, 2 = PENDING, 3 = MAINTENANCE)",
               "# TYPE monitor_status gauge"]
        for n, v in self.status.items():
            out.append(f'monitor_status{{monitor_name="{n}",monitor_type="http",monitor_url="https://{n}.example.com/",'
                       f'monitor_hostname="null",monitor_port="null"}} {v}')
            out.append(f'monitor_response_time{{monitor_name="{n}",monitor_type="http",monitor_url="https://{n}.example.com/",'
                       f'monitor_hostname="null",monitor_port="null"}} {42 if v == 1 else -1}')
        for n, d in self.cert_days.items():
            out.append(f'monitor_cert_days_remaining{{monitor_name="{n}",monitor_type="http"}} {d}')
        return "\n".join(out) + "\n"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None:
            want = "Basic " + base64.b64encode(f":{self.key}".encode()).decode()
            if request.headers.get("Authorization") != want:
                return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path != "/metrics":
            return web.Response(status=404)
        return web.Response(text=self.raw if self.raw is not None else self.text(), content_type="text/plain")


class FakeGatus(FakeBase):
    def __init__(self, token: str | None = None) -> None:
        super().__init__()
        self.token = token
        self.endpoints: list[dict[str, Any]] = [
            self.ep("core", "dns", True), self.ep("core", "web", True), self.ep("backup", "nightly", True)]
        self.raw: str | None = None
        self.status_override: int | None = None

    @staticmethod
    def ep(group: str, name: str, ok: bool, **extra: Any) -> dict[str, Any]:
        res = {"status": 200, "success": ok, "duration": 12_500_000, "timestamp": "2026-01-01T10:00:00Z",
               "conditionResults": [{"condition": "[STATUS] == 200", "success": ok}], **extra}
        return {"name": name, "group": group, "key": f"{group}_{name}", "results": [res]}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path != "/api/v1/endpoints/statuses":
            return web.Response(status=404)
        # Like Gatus: every endpoint is returned; page/pageSize select a window of each endpoint's results
        # (page 1 = the newest, oldest first within the page).
        page, size = int(request.query.get("page", 1)), int(request.query.get("pageSize", 20))
        out = []
        for e in self.endpoints:
            res = e["results"]
            end = max(len(res) - (page - 1) * size, 0)
            out.append({**e, "results": res[max(end - size, 0):end]})
        return web.json_response(out)


class FakeHealthchecks(FakeBase):
    def __init__(self, key: str = "synthetic-hc-key-0001") -> None:
        super().__init__()
        self.key = key
        self.checks: list[dict[str, Any]] = [
            {"name": "backup", "slug": "backup", "status": "up", "last_ping": "2026-01-01T10:00:00+00:00",
             "tags": "prod"},
            {"name": "report", "slug": "report", "status": "up", "last_ping": "2026-01-01T10:00:00+00:00",
             "tags": ""}]
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Api-Key") != self.key:
            return web.json_response({"error": "wrong api key"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path != "/api/v3/checks/":
            return web.Response(status=404)
        tags = request.query.getall("tag", [])
        rows = [c for c in self.checks if all(t in c["tags"].split() for t in tags)]
        return web.json_response({"checks": rows})


class FakeStatuspage(FakeBase):
    """An Atlassian Statuspage ``/api/v2/summary.json`` (synthetic, GET only, ETag revalidation)."""

    def __init__(self, name: str = "Example Cloud") -> None:
        super().__init__()
        self.name = name
        self.components: list[dict[str, Any]] = [
            self.comp("c1", "API"), self.comp("c2", "Dashboard"), self.comp("c3", "Webhooks")]
        self.incidents: list[dict[str, Any]] = []
        self.maintenances: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.status_override: int | None = None
        self.etag = '"v1"'
        self.not_modified = 0

    @staticmethod
    def comp(cid: str, name: str, status: str = "operational", **extra: Any) -> dict[str, Any]:
        return {"id": cid, "name": name, "status": status, "group": False,
                "updated_at": "2026-01-01T10:00:00.000Z", **extra}

    def body(self) -> dict[str, Any]:
        worst = any(c["status"] != "operational" for c in self.components)
        return {"page": {"id": "p1", "name": self.name, "url": "https://status.example.com"},
                "status": {"indicator": "minor" if worst else "none",
                           "description": "Partially Degraded Service" if worst else "All Systems Operational"},
                "components": self.components, "incidents": self.incidents,
                "scheduled_maintenances": self.maintenances}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path != "/api/v2/summary.json":
            return web.Response(status=404)
        if self.raw is None and request.headers.get("If-None-Match") == self.etag:
            self.not_modified += 1
            return web.Response(status=304, headers={"ETag": self.etag})
        import json

        return web.Response(text=self.raw if self.raw is not None else json.dumps(self.body()),
                            content_type="application/json", headers={"ETag": self.etag})


class FakeStatusFeed(FakeBase):
    """An RSS or Atom status feed at ``/history.rss`` / ``/history.atom`` (synthetic, GET only)."""

    def __init__(self, name: str = "Example Feed") -> None:
        super().__init__()
        self.name = name
        self.raw = ""
        self.content_type = "application/rss+xml"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path not in ("/history.rss", "/history.atom"):
            return web.Response(status=404)
        return web.Response(text=self.raw, content_type=self.content_type)


class FakeStatusOther(FakeBase):
    """A status page that is not Atlassian's: JSON documents (or feed text) at the given paths, 404 elsewhere."""

    def __init__(self, name: str = "Example Other") -> None:
        super().__init__()
        self.name = name
        self.documents: dict[str, Any] = {}
        self.asked: list[str] = []
        self.failing: set[str] = set()  # paths answered with a 503

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.asked.append(request.path)
        if request.path in self.failing:
            return web.Response(status=503)
        doc = self.documents.get(request.path)
        if doc is None:
            return web.Response(status=404)
        if isinstance(doc, str):
            return web.Response(text=doc, content_type="text/html" if doc.startswith("<!") else "application/rss+xml")
        return web.json_response(doc)
