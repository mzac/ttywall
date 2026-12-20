"""Fake PagerDuty REST v2 API (synthetic data, GET only): incidents, oncalls, abilities. Classic pagination."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

KEY = "pdkey_SYNTHETIC00000000000001"


def incident(number: int, title: str, created: str, urgency: str = "high", status: str = "triggered",
             service: str = "Checkout API", service_id: str = "PSVC001", priority: str | None = None,
             assignee: str | None = None) -> dict[str, Any]:
    return {"incident_number": number, "title": title, "summary": f"[#{number}] {title}", "created_at": created,
            "urgency": urgency, "status": status, "service": {"id": service_id, "summary": service},
            "priority": {"summary": priority} if priority else None,
            "assignments": [{"assignee": {"summary": assignee}}] if assignee else [],
            "body": {"details": "SECRET-DETAILS"}}


def oncall(user: str, uid: str, schedule: str | None, policy: str, level: int = 1,
           end: str | None = "2027-01-15T18:00:00Z") -> dict[str, Any]:
    return {"user": {"id": uid, "summary": user, "email": "secret@example.com"},
            "schedule": {"id": "PSCH", "summary": schedule} if schedule else None,
            "escalation_policy": {"id": "PPOL", "summary": policy}, "escalation_level": level, "start": None,
            "end": end}


class FakePagerDuty(FakeBase):
    def __init__(self, key: str | None = KEY) -> None:
        super().__init__()
        self.key = key
        self.incidents: list[dict[str, Any]] = []
        self.oncalls: list[dict[str, Any]] = []
        self.total: int | None = None  # override the reported total
        self.limited = False
        self.raw: str | None = None
        self.page_cap = 100
        self.forbidden = False  # answer 403 (a key without access)

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ("/incidents", "/oncalls", "/abilities")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("Authorization") != f"Token token={self.key}":
            return web.json_response({"error": {"message": "Unauthorized"}}, status=401)
        if self.forbidden:
            return web.json_response({"error": {"message": "Forbidden"}}, status=403)
        if self.limited:
            return web.json_response({"error": {"message": "rate"}}, status=429, headers={"ratelimit-reset": "30"})
        p = request.path
        if p == "/abilities":
            return web.json_response({"abilities": ["teams"]})
        q = request.query
        if p == "/incidents":
            rows = [i for i in self.incidents if i["status"] in q.getall("statuses[]", [i["status"]])
                    and i["service"]["id"] in q.getall("service_ids[]", [i["service"]["id"]])
                    and i["urgency"] in q.getall("urgencies[]", [i["urgency"]])]
            field = "incidents"
        else:
            rows, field = list(self.oncalls), "oncalls"
        limit = min(int(q.get("limit", "25")), self.page_cap)
        offset = int(q.get("offset", "0"))
        body = {field: rows[offset: offset + limit], "limit": limit, "offset": offset,
                "more": offset + limit < len(rows), "total": self.total if self.total is not None else len(rows)}
        return web.Response(text=self.raw if self.raw is not None else json.dumps(body),
                            content_type="application/json")
