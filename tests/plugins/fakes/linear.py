"""Fake Linear GraphQL API (synthetic data): answers the issue queries and notes anything else."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

KEY = "lin_api_SYNTHETICLINEARKEY000001"


def issue(tid: str, title: str, created: str, priority: int = 0, state: str = "unstarted",
          assignee: str | None = None, sla: str | None = None) -> dict[str, Any]:
    return {"identifier": tid, "title": title, "createdAt": created, "priority": priority, "slaBreachesAt": sla,
            "team": {"key": tid.split("-")[0]}, "state": {"type": state},
            "assignee": {"id": "u1", "displayName": assignee} if assignee else None}


class FakeLinear(FakeBase):
    def __init__(self, key: str = KEY) -> None:
        super().__init__()
        self.key = key
        self.items: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.limited = False
        self.error: str | None = None  # an error code for every query
        self.raw: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "POST" and path == "/graphql"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != self.key:
            return web.json_response({"errors": [{"extensions": {"code": "AUTHENTICATION_ERROR"}}]}, status=400)
        body = await request.json()
        self.sent.append(body)
        doc, variables = body["query"], body["variables"]
        if not doc.startswith("query ") or "mutation" in doc:
            self.violations.append(("POST", doc))
        if self.limited:
            return web.json_response({"errors": [{"extensions": {"code": "RATELIMITED"}}]}, status=400)
        if self.error:
            return web.json_response({"errors": [{"message": "no", "extensions": {"code": self.error}}]})
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        f = variables["filter"]
        rows = [i for i in self.items if i["state"]["type"] in f["state"]["type"]["in"]]
        if "team" in f:
            rows = [i for i in rows if i["team"]["key"] in f["team"]["key"]["in"]]
        nodes = []
        for i in rows[: variables["first"]]:
            node = {k: v for k, v in i.items() if f" {k}" in doc.split("nodes {")[1]}
            if node.get("assignee"):
                node["assignee"] = {k: v for k, v in node["assignee"].items()
                                    if f"assignee {{ {k} }}" in doc}
            nodes.append(node)
        return web.json_response({"data": {"issues": {"nodes": nodes}}})
