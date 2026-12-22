"""Fake Discord REST API (synthetic data, GET only): channels and their messages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "SYNTHETIC.discord.bot-token"
ALICE = {"id": "100000000000000001", "username": "alice", "global_name": "Alice Example"}
BOB = {"id": "100000000000000002", "username": "bob.sample", "global_name": None}


def message(mid: str, author: dict[str, Any], content: str, ts: float, type_: int = 0, **extra: Any) -> dict[str, Any]:
    return {"id": mid, "type": type_, "author": author, "content": content, "mentions": [], "embeds": [],
            "attachments": [], "timestamp": datetime.fromtimestamp(ts, timezone.utc).isoformat(), **extra}


class FakeDiscord(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.channels = {"200000000000000001": {"name": "ops", "type": 0},
                         "200000000000000002": {"type": 1}, "200000000000000003": {"name": "cat", "type": 4}}
        self.messages: dict[str, list[dict[str, Any]]] = {}
        self.raw: str | None = None
        self.status = 200

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/api/v10/channels/")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bot {TOKEN}":
            return web.json_response({"message": "401: Unauthorized"}, status=401)
        if self.status != 200:
            return web.json_response({"message": "nope"}, status=self.status, headers={"Retry-After": "5"})
        if self.raw is not None:
            return web.Response(text=self.raw)
        parts = request.path.split("/")[3:]  # after /api/v10
        c = self.channels.get(parts[1])
        if c is None:
            return web.json_response({"message": "Unknown Channel"}, status=404)
        if len(parts) == 2:
            return web.json_response(c)
        rows = sorted(self.messages.get(parts[1], []), key=lambda m: m["timestamp"], reverse=True)
        return web.json_response(rows[: int(request.query["limit"])])
