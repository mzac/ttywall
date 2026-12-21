"""Fake Slack Web API (synthetic data, GET only): conversations.history/info, users.info."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "xoxb-SYNTHETIC-0000-0000"


class FakeSlack(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.channels: dict[str, dict[str, Any]] = {"C01": {"name": "ops"}, "C02": {"name": "random"},
                                                    "D01": {"is_im": True}}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.users = {"U01": {"name": "alice", "real_name": "Alice Example", "profile": {"display_name": "alice"}},
                      "U02": {"name": "bob", "real_name": "Bob Sample", "profile": {"display_name": ""}}}
        self.error: str | None = None
        self.status = 200
        self.raw: str | None = None
        self.users_error: str | None = None
        self.history_budget: int | None = None  # history calls answered before 429 (a rate limit per method)

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ("/api/conversations.history", "/api/conversations.info",
                                            "/api/users.info")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.json_response({"ok": False, "error": "invalid_auth"})
        if self.status != 200:
            return web.Response(status=self.status, headers={"Retry-After": "30"})
        if self.raw is not None:
            return web.Response(text=self.raw)
        q = request.query
        if self.error and request.path.endswith("history"):
            return web.json_response({"ok": False, "error": self.error})
        if request.path.endswith("history"):
            if self.history_budget is not None:
                if self.history_budget <= 0:
                    return web.Response(status=429, headers={"Retry-After": "60"})
                self.history_budget -= 1
            rows = [m for m in self.messages.get(q["channel"], []) if float(m["ts"]) >= float(q["oldest"])]
            rows.sort(key=lambda m: -float(m["ts"]))
            return web.json_response({"ok": True, "messages": rows[: int(q["limit"])]})
        if request.path.endswith("info") and "conversations" in request.path:
            c = self.channels.get(q["channel"])
            if c is None:
                return web.json_response({"ok": False, "error": "channel_not_found"})
            return web.json_response({"ok": True, "channel": {"id": q["channel"], **c}})
        if self.users_error:
            return web.json_response({"ok": False, "error": self.users_error})
        u = self.users.get(q["user"])
        return web.json_response({"ok": True, "user": u} if u else {"ok": False, "error": "user_not_found"})
