"""Fake Zammad REST API (synthetic data, GET only): /api/v1/tickets/search (page/per_page, expand) and users/me."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC-ZAMMAD-TOKEN-0001"


def ticket(number: int, title: str, created: str, priority: str = "2 normal", owner_id: int = 1,
           group: str = "Support", escalation: str | None = None, state: str = "open") -> dict[str, Any]:
    return {"escalation_at": escalation, "state": state, "id": number + 1000, "number": str(number), "title": title, "created_at": created, "priority": priority,
            "owner_id": owner_id, "owner": "agent.smith@example.com" if owner_id > 1 else "-", "group": group,
            "customer": "SECRET-CUSTOMER", "note": "SECRET-BODY-TEXT"}


class FakeZammad(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.searches: dict[str, list[dict[str, Any]]] = {}  # substring of the query -> tickets
        self.bad: set[str] = set()
        self.raw: Any = None
        self.queries: list[str] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ("/api/v1/tickets/search", "/api/v1/users/me")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Token token={TOKEN}":
            return web.json_response({"error": "unauthorized"}, status=401)
        if request.path.endswith("/users/me"):
            return web.json_response({"id": 5, "login": "SECRET-LOGIN"})
        q = request.query
        self.queries.append(q["query"])
        if any(b in q["query"] for b in self.bad):
            return web.json_response({"error": "bad query"}, status=422)
        if self.raw is not None:
            return web.json_response(self.raw)
        found: list[dict[str, Any]] = []
        for k, v in self.searches.items():
            if k in q["query"]:
                found = v
                break
        per, page = int(q["per_page"]), int(q["page"])
        return web.json_response(found[(page - 1) * per: page * per])
