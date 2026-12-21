"""Fake JSM Operations API (synthetic data, GET only): /{cloudId}/v1/alerts with a search query and paging."""

from __future__ import annotations

import base64
import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC-JSM-OPS-TOKEN-0001"
EMAIL = "svc-wall@example.com"
CLOUD = "11111111-2222-3333-4444-555555555555"


def alert(tiny: str, message: str, created: str, priority: str = "P3", acknowledged: bool = False,
          snoozed: bool = False, status: str = "open") -> dict[str, Any]:
    return {"id": "uuid-" + tiny, "tinyId": tiny, "alias": "SECRET-ALIAS", "message": message, "status": status,
            "acknowledged": acknowledged, "snoozed": snoozed, "createdAt": created, "priority": priority,
            "description": "SECRET-BODY-TEXT", "responders": [{"type": "user", "id": "SECRET-USER-ID"}],
            "owner": "dev@example.com", "teams": [{"id": "team-1"}]}


class FakeJsmOps(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.searches: dict[str, list[dict[str, Any]]] = {}  # substring of the query -> alerts
        self.bad: set[str] = set()
        self.raw: str | None = None
        self.limited = False
        self.has_next = False
        self.queries: list[str] = []
        self.sizes: list[str] = []
        self.schedules: dict[str, list[str]] = {}  # schedule name -> people on call
        self.teams: dict[str, str] = {"team-1": "NetOps", "team-2": "Service Desk"}
        self.denied: set[str] = set()  # paths answered 403 ("/v1/teams", "/v1/schedules", "/on-calls")
        self.missing: set[str] = set()  # paths answered 404 (a list this site does not offer)

    def allowed(self, method: str, path: str) -> bool:
        if method != "GET":
            return False
        if path in (f"/{CLOUD}/v1/alerts", f"/{CLOUD}/v1/teams", f"/{CLOUD}/v1/schedules"):
            return True
        return path.startswith(f"/{CLOUD}/v1/schedules/") and path.endswith("/on-calls")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        a = request.headers.get("Authorization", "")
        if a != "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode():
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.limited:
            return web.json_response({}, status=429, headers={"Retry-After": "30"})
        path = request.path[len(CLOUD) + 1:]
        if path in self.denied or (path.endswith("/on-calls") and "/on-calls" in self.denied):
            return web.json_response({"message": "forbidden"}, status=403)
        if path in self.missing:
            return web.json_response({"message": "not found"}, status=404)
        if path == "/v1/teams":
            return web.json_response({"values": [{"id": i, "name": n} for i, n in self.teams.items()]})
        if path == "/v1/schedules":
            return web.json_response({"values": [{"id": "sched-" + n.lower().replace(" ", "-"), "name": n, "timezone": "UTC"}
                                                 for n in self.schedules]})
        if path.endswith("/on-calls"):
            sid = path.split("/")[3]
            name = next((n for n in self.schedules if "sched-" + n.lower().replace(" ", "-") == sid), "")
            if not name:
                return web.json_response({"message": "not found"}, status=404)
            return web.json_response({"data": {"_parent": {"id": "x", "name": name},
                                               "onCallRecipients": self.schedules.get(name, [])}})
        q = request.query.get("query", "")
        self.queries.append(q)
        self.sizes.append(request.query.get("size", ""))
        if any(b in q for b in self.bad):
            return web.json_response({"message": "bad query SECRET-QUERY"}, status=400)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        found: list[dict[str, Any]] = []
        for k, v in self.searches.items():
            if k in q:
                found = v
                break
        size = int(request.query.get("size", "20"))
        body: dict[str, Any] = {"values": found[:size], "paging": {"first": "x"}}
        if self.has_next or len(found) > size:
            body["paging"]["next"] = "https://example.com/next"
        return web.Response(text=json.dumps(body), content_type="application/json")
