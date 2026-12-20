"""A fake Home Assistant WebSocket API for tests (synthetic data from fixtures/ha_home.json).

Read-only enforcement: every command that is not on the allow-list is recorded in ``violations``
(tests assert it stays empty). ``token`` is the only token accepted.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "ha_home.json"
ALLOWED = {"subscribe_entities", "subscribe_events", "unsubscribe_events", "ping",
           "config/label_registry/list", "config/area_registry/list", "config/device_registry/list",
           "config/entity_registry/list", "get_states", "history/history_during_period"}


class FakeHA:
    def __init__(self, token: str = "synthetic-token-1234", registry_unauthorized: bool = False,
                 non_admin: bool = False) -> None:
        self.data = json.loads(FIXTURE.read_text())
        self.token = token
        self.registry_unauthorized = registry_unauthorized
        self.non_admin = non_admin  # subscribe_events only for Home Assistant's allow-list (no timer.finished)
        self.states: dict[str, dict[str, Any]] = copy.deepcopy(self.data["states"])
        self.commands: list[dict[str, Any]] = []
        self.violations: list[str] = []
        self.connections = 0
        self.camera_requests: list[tuple[str, str, str]] = []
        self.clock = time.time
        self.garbage = False  # answer the first command with text that is not JSON
        self.silent = False  # stop answering everything (a hung connection)
        self._clients: list[Any] = []  # (ws, {sub_id: ids})
        self._subs: dict[Any, dict[int, set[str]]] = {}
        self._ev_subs: dict[Any, dict[int, str]] = {}
        self.server: TestServer | None = None
        self.state_gate: asyncio.Event | None = None  # when set, /api/states answers only once it is set

    # -- lifecycle --

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/api/websocket", self._ws)
        app.router.add_route("*", "/api/camera_proxy/{entity}", self._camera)
        app.router.add_route("*", "/api/states/{entity}", self._state)
        self.server = TestServer(app)
        await self.server.start_server()
        return f"http://127.0.0.1:{self.server.port}"

    async def _camera(self, request: web.Request) -> web.StreamResponse:
        """camera_proxy: one synthetic picture (a camera.* entity of the fixture or any name), GET only."""
        from tests.camfakes import card, jpeg

        self.camera_requests.append((request.method, request.path, request.headers.get("Authorization", "")))
        if request.method != "GET":
            self.violations.append(f"{request.method} {request.path}")
            return web.Response(status=405)
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        if request.match_info["entity"] == "camera.missing":
            return web.Response(status=404)
        return web.Response(body=jpeg(card(160, 90, "H")), content_type="image/jpeg")

    async def _state(self, request: web.Request) -> web.StreamResponse:
        """REST state of one entity (GET only), as Home Assistant answers it."""
        if self.state_gate is not None:
            await self.state_gate.wait()
        if request.method != "GET":
            self.violations.append(f"{request.method} {request.path}")
            return web.Response(status=405)
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401)
        st = self.states.get(request.match_info["entity"])
        if st is None:
            return web.Response(status=404)
        return web.json_response({"entity_id": request.match_info["entity"], "state": st["s"],
                                  "attributes": st.get("a", {})})

    async def stop(self) -> None:
        await self.drop()
        if self.server:
            await self.server.close()
            self.server = None

    async def drop(self) -> None:
        for ws in list(self._subs):
            await ws.close()

    # -- test controls --

    async def set_state(self, eid: str, state: str, attrs: dict[str, Any] | None = None) -> None:
        cur = self.states.setdefault(eid, {"s": state, "a": {}})
        cur["s"] = state
        diff: dict[str, Any] = {"s": state, "lc": self.clock(), "lu": self.clock()}
        if attrs:
            cur["a"].update(attrs)
            diff["a"] = attrs
        for ws, subs in list(self._subs.items()):
            for sid, ids in subs.items():
                if eid in ids:
                    await ws.send_json({"id": sid, "type": "event", "event": {"c": {eid: {"+": diff}}}})

    async def registry_changed(self, eid: str, labels: list[str]) -> None:
        for e in self.data["entities"]:
            if e["entity_id"] == eid:
                e["labels"] = labels
        for ws, evs in list(self._ev_subs.items()):
            for sid in evs:
                await ws.send_json({"id": sid, "type": "event", "event": {"event_type": evs[sid]}})

    async def fire(self, event_type: str, data: dict[str, Any]) -> None:
        """A Home Assistant bus event to the connections subscribed to it."""
        for ws, evs in list(self._ev_subs.items()):
            for sid, et in list(evs.items()):
                if et == event_type:
                    await ws.send_json({"id": sid, "type": "event", "event": {"event_type": et, "data": data}})

    def sent(self, type_: str) -> list[dict[str, Any]]:
        return [c for c in self.commands if c.get("type") == type_]

    # -- protocol --

    def _initial(self, ids: list[str]) -> dict[str, Any]:
        now = self.clock()
        return {"a": {e: {"s": s["s"], "a": s["a"], "lc": now, "lu": now} for e, s in self.states.items() if e in ids}}

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connections += 1
        await ws.send_json({"type": "auth_required", "ha_version": self.data["ha_version"]})
        auth = await ws.receive_json()
        if auth.get("type") != "auth" or auth.get("access_token") != self.token:
            await ws.send_json({"type": "auth_invalid", "message": "Invalid access token or password"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok", "ha_version": self.data["ha_version"]})
        self._subs[ws] = {}
        self._ev_subs[ws] = {}
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                cmd = json.loads(msg.data)
                self.commands.append(cmd)
                if self.silent:
                    continue
                if self.garbage:
                    await ws.send_str("<html>not json</html>")
                    continue
                await self._handle(ws, cmd)
        finally:
            self._subs.pop(ws, None)
            self._ev_subs.pop(ws, None)
        return ws

    async def _result(self, ws: web.WebSocketResponse, cmd: dict[str, Any], result: Any = None) -> None:
        await ws.send_json({"id": cmd["id"], "type": "result", "success": True, "result": result})

    async def _handle(self, ws: web.WebSocketResponse, cmd: dict[str, Any]) -> None:
        t = cmd.get("type", "")
        is_forecast = (t == "call_service" and cmd.get("domain") == "weather" and cmd.get("service") == "get_forecasts")
        if t not in ALLOWED and not is_forecast:
            self.violations.append(t)
            await ws.send_json({"id": cmd["id"], "type": "result", "success": False,
                                "error": {"code": "unknown_command", "message": "not allowed in the fake"}})
            return
        if t == "ping":
            await ws.send_json({"id": cmd["id"], "type": "pong"})
        elif t.startswith("config/") and self.registry_unauthorized:
            await ws.send_json({"id": cmd["id"], "type": "result", "success": False,
                                "error": {"code": "unauthorized", "message": "Unauthorized"}})
        elif t == "config/label_registry/list":
            await self._result(ws, cmd, self.data["labels"])
        elif t == "config/area_registry/list":
            await self._result(ws, cmd, self.data["areas"])
        elif t == "config/device_registry/list":
            await self._result(ws, cmd, self.data["devices"])
        elif t == "config/entity_registry/list":
            await self._result(ws, cmd, self.data["entities"])
        elif t == "get_states":
            await self._result(ws, cmd, [{"entity_id": e, "state": v["s"], "attributes": v["a"]}
                                         for e, v in self.states.items()])
        elif t == "subscribe_entities":
            ids = set(cmd["entity_ids"])
            self._subs[ws][cmd["id"]] = ids
            await self._result(ws, cmd)
            await ws.send_json({"id": cmd["id"], "type": "event", "event": self._initial(list(ids))})
        elif t == "subscribe_events" and self.non_admin and cmd["event_type"] == "timer.finished":
            await ws.send_json({"id": cmd["id"], "type": "result", "success": False,
                                "error": {"code": "unauthorized", "message": "Unauthorized"}})
        elif t == "subscribe_events":
            self._ev_subs[ws][cmd["id"]] = cmd["event_type"]
            await self._result(ws, cmd)
        elif t == "unsubscribe_events":
            self._subs[ws].pop(cmd["subscription"], None)
            await self._result(ws, cmd)
        elif t == "history/history_during_period":
            res = {e: [{"s": str(v), "lu": self.clock() - 100 * (len(vals) - i)} for i, v in enumerate(vals)]
                   for e in cmd["entity_ids"] for vals in [self.data["history"].get(e, [])] if vals}
            await self._result(ws, cmd, res)
        elif is_forecast:
            eid = cmd["target"]["entity_id"]
            kind = cmd["service_data"]["type"]
            await self._result(ws, cmd, {"context": {}, "response": {eid: {"forecast": self.data["forecast"][kind]}}})
