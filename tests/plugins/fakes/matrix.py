"""Fake Matrix client-server API (synthetic data, GET only): whoami, m.direct, room state, messages, profiles."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TOKEN = "syt_SYNTHETIC_0001"
OPS = "!opsroom:example.com"
DM = "!dmroom:example.com"
BOT = "@wall:example.com"


def event(eid: str, sender: str, body: str, ts_ms: int, msgtype: str = "m.text", **content: Any) -> dict[str, Any]:
    return {"type": "m.room.message", "event_id": eid, "sender": sender, "origin_server_ts": ts_ms,
            "content": {"msgtype": msgtype, "body": body, **content}}


class FakeMatrix(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.state: dict[str, dict[str, dict[str, Any]]] = {
            OPS: {"m.room.name": {"name": "Operations"}}, DM: {"m.room.name": {"name": "bob"}},
            "!alias:example.com": {"m.room.canonical_alias": {"alias": "#lab:example.com"}},
            "!unnamed:example.com": {},
            "!secret:example.com": {"m.room.name": {"name": "Secret"},
                                    "m.room.encryption": {"algorithm": "m.megolm.v1.aes-sha2"}}}
        self.direct = {"@bob:example.com": [DM]}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self.names = {"@alice:example.com": "Alice Example", "@bob:example.com": "Bob Sample"}
        self.raw: str | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/_matrix/client/v3/")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.json_response({"errcode": "M_UNKNOWN_TOKEN"}, status=401)
        if self.raw is not None:
            return web.Response(text=self.raw)
        parts = request.path.split("/")[4:]  # after /_matrix/client/v3
        missing = web.json_response({"errcode": "M_NOT_FOUND"}, status=404)
        if parts == ["account", "whoami"]:
            return web.json_response({"user_id": BOT})
        if parts[0] == "user":
            return web.json_response(self.direct)
        if parts[0] == "profile":
            name = self.names.get(parts[1])
            return web.json_response({"displayname": name}) if name else missing
        room = parts[1]
        if room not in self.state:
            return web.json_response({"errcode": "M_FORBIDDEN"}, status=403)
        if parts[2] == "state":
            s = self.state[room].get(parts[3])
            return web.json_response(s) if s is not None else missing
        rows = sorted(self.events.get(room, []), key=lambda e: -e["origin_server_ts"])
        return web.json_response({"chunk": rows[: int(request.query["limit"])]})
