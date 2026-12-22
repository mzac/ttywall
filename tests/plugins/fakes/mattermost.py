"""Fake Mattermost API v4 (synthetic data, GET only): channels, posts, users."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "mmtoken_SYNTHETIC_0001"


def post(pid: str, user: str, message: str, create_ms: int, type_: str = "") -> dict[str, Any]:
    return {"id": pid, "user_id": user, "message": message, "create_at": create_ms, "type": type_, "delete_at": 0}


class FakeMattermost(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.channels = {"town": {"display_name": "Town Square", "type": "O"},
                         "dm1": {"display_name": "", "type": "D"}}
        self.posts: dict[str, list[dict[str, Any]]] = {}
        self.users = {"u1": {"username": "alice"}, "u2": {"username": "bob.sample"}}
        self.raw: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/api/v4/")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.json_response({"message": "Invalid or expired session"}, status=401)
        if self.raw is not None:
            return web.Response(text=self.raw)
        parts = request.path.split("/")  # '', api, v4, kind, id, [posts]
        kind, ident = parts[3], parts[4]
        if kind == "users":
            u = self.users.get(ident)
            return web.json_response(u or {"message": "nope"}, status=200 if u else 404)
        if kind == "channels" and len(parts) == 5:
            c = self.channels.get(ident)
            return web.json_response(c or {"message": "nope"}, status=200 if c else 404)
        rows = sorted(self.posts.get(ident, []), key=lambda p: -p["create_at"])[: int(request.query["per_page"])]
        return web.json_response({"order": [p["id"] for p in rows], "posts": {p["id"]: p for p in rows}})
