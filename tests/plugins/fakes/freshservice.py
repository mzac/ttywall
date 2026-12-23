"""Fake Freshservice and Freshdesk ticket filters (synthetic data, GET only)."""

from __future__ import annotations

import base64
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC-FRESH-KEY-0001"
PATHS = {"/api/v2/tickets/filter": ("tickets", 100), "/api/v2/search/tickets": ("results", 30)}


def ticket(number: int, subject: str, created: str, priority: int = 2, responder: int | None = None,
           status: int = 2, due: str | None = None, fr_due: str | None = None) -> dict[str, Any]:
    return {"fr_due_by": fr_due, "id": number, "subject": subject, "created_at": created, "priority": priority, "responder_id": responder,
            "status": status, "due_by": due, "requester_id": 900001, "description_text": "SECRET-BODY-TEXT",
            "custom_fields": {"cf_customer": "SECRET-CUSTOMER"}}


class FakeFreshservice(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.filters: dict[str, list[dict[str, Any]]] = {}  # substring of the query -> tickets
        self.wrapped = True  # Freshservice wraps one ticket in "ticket", Freshdesk does not
        self.with_total = True  # Freshdesk always answers one
        self.bad: set[str] = set()
        self.raw: Any = None
        self.limited: str | None = None  # Retry-After of a 429
        self.queries: list[str] = []
        self.params: list[dict[str, str]] = []
        self.answered: dict[int, str] = {}  # ticket -> first_responded_at
        self.looked_up: list[int] = []
        self.single: dict[int, int] = {}  # ticket -> HTTP status instead of the ticket

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in PATHS or path.rsplit("/", 1)[0] == "/api/v2/tickets" and path[-1].isdigit())

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != "Basic " + base64.b64encode(f"{TOKEN}:X".encode()).decode():
            return web.json_response({"code": "invalid_credentials"}, status=401)
        if self.limited is not None:
            return web.json_response({}, status=429, headers={"Retry-After": self.limited})
        if request.path not in PATHS:  # one ticket with its stats
            number = int(request.path.rsplit("/", 1)[1])
            self.looked_up.append(number)
            assert request.query.get("include") == "stats"
            if number in self.single:
                return web.json_response({}, status=self.single[number], headers={"Retry-After": "60"})
            ticket_ = {"id": number, "description_text": "SECRET-BODY-TEXT",
                       "stats": {"first_responded_at": self.answered.get(number)}}
            return web.json_response({"ticket": ticket_} if self.wrapped else ticket_)
        query = request.query["query"]
        self.queries.append(query)
        self.params.append(dict(request.query))
        if not (query.startswith('"') and query.endswith('"')) or any(b in query for b in self.bad):
            return web.json_response({"description": "Validation failed"}, status=400)
        if self.raw is not None:
            return web.json_response(self.raw)
        key, size = PATHS[request.path]
        found = next((v for k, v in self.filters.items() if k in query), [])
        page = int(request.query["page"])
        body: dict[str, Any] = {key: found[(page - 1) * size: page * size]}
        if self.with_total:
            body["total"] = len(found)
        return web.json_response(body)
