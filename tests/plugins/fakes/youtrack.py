"""Fake YouTrack REST API (synthetic data, ``GET /api/issues`` only)."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "perm:SYNTHETICYOUTRACKTOKEN0001"


def issue(tid: str, title: str, created: float, priority: str = "Normal", state: str = "Open",
          assignee: str | None = None) -> dict[str, Any]:
    return {"idReadable": tid, "summary": title, "created": int(created * 1000), "description": "SECRET-BODY-TEXT",
            "resolved": None, "project": {"shortName": tid.split("-")[0]},
            "customFields": [
                {"name": "Priority", "value": {"name": priority}},
                {"name": "State", "value": {"name": state}},
                {"name": "Assignee", "value": {"name": assignee} if assignee else None},
                {"name": "Customer", "value": {"name": "SECRET-CUSTOMER"}}]}


class FakeYouTrack(FakeBase):
    def __init__(self, token: str = TOKEN, prefix: str = "") -> None:
        super().__init__()
        self.token = token
        self.items: list[dict[str, Any]] = []
        self.limited = False
        self.raw: str | None = None
        self.redirect_to: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path == "/api/issues"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"error": "Unauthorized"}, status=401)
        if self.limited:
            return web.json_response({}, status=429, headers={"Retry-After": "120"})
        if self.redirect_to:
            return web.Response(status=302, headers={"Location": self.redirect_to})
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        query = request.query["query"]
        if "bogus" in query:
            return web.json_response({"error": "invalid_query"}, status=400)
        rows = self.items
        if "project: " in query:
            project = query.split("project: ")[1].split()[0]
            rows = [i for i in rows if i["project"]["shortName"] == project]
        fields = request.query["fields"]
        keep = set(request.query.getall("customFields", []))
        out = []
        for i in rows[: int(request.query["$top"])]:
            d = {k: v for k, v in i.items() if k in fields.split("(")[0].split(",") or f",{k}" in f",{fields}"}
            if "customFields" in d:
                d["customFields"] = [f for f in d["customFields"] if f["name"] in keep]
            out.append(d)
        return web.json_response(out)
