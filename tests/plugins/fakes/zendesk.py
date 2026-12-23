"""Fake Zendesk API (synthetic data, GET only): search.json, views/{id}/tickets.json and users/me.json."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC-ZENDESK-TOKEN-0001"
EMAIL = "agent@example.com"


def ticket(number: int, subject: str, created: str, priority: str | None = "normal", assignee: int | None = None,
           status: str = "open", slas: list[tuple[str, str, str]] | None = None) -> dict[str, Any]:
    """``slas``: (metric, stage, breach_at)."""
    metrics = [{"metric": m, "stage": s, "breach_at": b} for m, s, b in slas or []]
    return {"slas": {"policy_metrics": metrics}, "id": number, "subject": subject, "created_at": created, "priority": priority, "assignee_id": assignee,
            "status": status, "requester_id": 900001, "description": "SECRET-BODY-TEXT", "result_type": "ticket",
            "via": {"source": {"from": {"name": "SECRET-CUSTOMER"}}}}


class FakeZendesk(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.searches: dict[str, list[dict[str, Any]]] = {}  # substring of the query -> tickets
        self.views: dict[int, list[dict[str, Any]]] = {}
        self.bad: set[str] = set()
        self.raw: Any = None
        self.limited: str | None = None  # Retry-After of a 429
        self.anonymous = False
        self.queries: list[str] = []
        self.includes: list[str | None] = []
        self.auth: list[str] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in ("/api/v2/search.json", "/api/v2/users/me.json")
                                    or (path.startswith("/api/v2/views/") and path.endswith("/tickets.json")))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        auth = request.headers.get("Authorization", "")
        self.auth.append(auth.split(" ")[0])
        basic = "Basic " + base64.b64encode(f"{EMAIL}/token:{TOKEN}".encode()).decode()
        if auth not in (f"Bearer {TOKEN}", basic):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.limited is not None:
            return web.json_response({}, status=429, headers={"Retry-After": self.limited})
        if request.path.endswith("/users/me.json"):
            return web.json_response({"user": {"id": None if self.anonymous else 5, "name": "SECRET-LOGIN"}})
        if self.raw is not None:
            return web.json_response(self.raw)
        per = int(request.query["per_page"])
        include = request.query.get("include")
        self.includes.append(include)
        view = request.path.startswith("/api/v2/views/")
        side = include == ("slas" if view else "tickets(slas)")  # SLAs only come when asked for
        strip = lambda rows: rows if side else [{k: v for k, v in r.items() if k != "slas"} for r in rows]  # noqa: E731
        if request.path.startswith("/api/v2/views/"):
            vid = int(request.path.split("/")[4])
            if vid not in self.views:
                return web.json_response({"error": "RecordNotFound"}, status=404)
            found = self.views[vid]
            return web.json_response({"tickets": strip(found[:per]), "count": len(found), "next_page": None})
        q = request.query["query"]
        self.queries.append(q)
        if any(b in q for b in self.bad):
            return web.json_response({"error": "invalid"}, status=422)
        found = next((v for k, v in self.searches.items() if k in q), [])
        return web.json_response({"results": strip(found[:per]), "count": len(found), "next_page": None})
