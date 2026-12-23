"""Fake Redmine REST API (synthetic data, GET only): /issues.json (limit/offset/total_count) and users/current."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

KEY = "SYNTHETIC-REDMINE-API-KEY-0001"


def issue(num: int, subject: str, created: str, priority: str | None = "Normal", assignee: str | None = None,
          project: str = "Operations", due: str | None = None,
          closed: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"id": num, "subject": subject, "created_on": created, "project": {"id": 1, "name": project},
                           "description": "SECRET-BODY-TEXT", "author": {"id": 9, "name": "SECRET-AUTHOR"}}
    out["status"] = {"id": 5 if closed else 1, "name": "Closed" if closed else "New", "is_closed": closed}
    if due:
        out["due_date"] = due
    if priority:
        out["priority"] = {"id": 2, "name": priority}
    if assignee:
        out["assigned_to"] = {"id": 7, "name": assignee}
    return out


class FakeRedmine(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.searches: dict[str, list[dict[str, Any]]] = {}  # value of project_id -> issues
        self.bad: set[str] = set()
        self.raw: Any = None
        self.seen: list[dict[str, str]] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ("/issues.json", "/users/current.json")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Redmine-API-Key") != KEY:
            return web.Response(status=401)
        if request.path.endswith("current.json"):
            return web.json_response({"user": {"id": 7, "login": "SECRET-LOGIN"}})
        q = dict(request.query)
        self.seen.append(q)
        if q.get("project_id") in self.bad:
            return web.json_response({"errors": ["bad"]}, status=422)
        if self.raw is not None:
            return web.json_response(self.raw)
        found = self.searches.get(q.get("project_id", ""), [])
        lim, off = int(q["limit"]), int(q["offset"])
        return web.json_response({"issues": found[off: off + lim], "total_count": len(found), "offset": off,
                                  "limit": lim})
