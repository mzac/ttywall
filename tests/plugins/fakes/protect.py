"""A fake UniFi Protect console (Integration API, shapes from Ubiquiti's published OpenAPI document): cameras,
snapshot, rtsps-stream, meta/info. Anything but GET on an allowed path is a violation."""
from __future__ import annotations

import asyncio
import json
import re

from aiohttp import web

from tests.camfakes import card, jpeg
from tests.plugins.fakes.base import FakeBase

ALLOWED = [re.compile(p) for p in (r"/proxy/protect/integration/v1/meta/info", r"/proxy/protect/integration/v1/cameras",
                                   r"/proxy/protect/integration/v1/sensors", r"/proxy/protect/integration/v1/lights",
                                   r"/proxy/protect/integration/v1/nvrs", r"/proxy/protect/integration/v1/locks",
                                   r"/proxy/protect/integration/v1/chimes",
                                   r"/proxy/protect/integration/v1/subscribe/events",
                                   r"/proxy/protect/integration/v1/cameras/[A-Za-z0-9_-]+/snapshot",
                                   r"/proxy/protect/integration/v1/cameras/[A-Za-z0-9_-]+/rtsps-stream")]


class FakeProtect(FakeBase):
    def __init__(self, key: str = "synthetic-protect-key-0001") -> None:
        super().__init__()
        self.key = key
        self.cameras = [{"id": "cam0001", "name": "Front", "state": "CONNECTED", "modelKey": "camera"},
                        {"id": "cam0002", "name": "Rear", "state": "DISCONNECTED", "modelKey": "camera"}]
        self.sensors = [{"id": "sen0001", "name": "Garage door", "state": "CONNECTED", "isOpened": True,
                         "batteryStatus": {"percentage": 80, "isLow": False},
                         "stats": {"temperature": {"value": 18.5, "status": "NEUTRAL"}, "humidity": {"value": 45, "status": "NEUTRAL"},
                                   "light": {"value": 10, "status": "NEUTRAL"}}},
                        {"id": "sen0002", "name": "Cellar", "state": "CONNECTED", "isLeakDetected": True,
                         "batteryStatus": {"percentage": 8, "isLow": True}, "stats": {}}]
        self.lights = [{"id": "lig0001", "name": "Floodlight", "state": "CONNECTED", "isLightOn": False}]
        self.nvrs = [{"id": "nvr0001", "name": "Console", "modelKey": "nvr",
                      "doorbellSettings": {"defaultMessageText": "WELCOME", "customMessages": ["BACK SOON", "NO SOLICITING"]}}]
        self.locks = [{"id": "loc0001", "name": "Front door", "state": "CONNECTED", "lockStatus": "CLOSED"},
                      {"id": "loc0002", "name": "Shed", "state": "CONNECTED", "lockStatus": "JAMMED_WHILE_CLOSING"}]
        self.chimes = [{"id": "chi0001", "name": "Hall chime", "state": "CONNECTED"},
                       {"id": "chi0002", "name": "Upstairs chime", "state": "DISCONNECTED"}]
        self.ws: list[web.WebSocketResponse] = []
        self.ws_received: list[str] = []      # anything a client sent on the event socket (must stay empty)
        self.ws_connects = 0
        self.missing: set[str] = set()     # list paths answered with 404 (an older console)
        self.streams: dict[str, dict] = {}
        self.picture = jpeg(card(320, 180, "P"))
        self.fail_next = 0          # answer this many snapshot requests with 500 "Unexpected error"
        self.snap_delay = 0.0       # seconds a snapshot takes
        self.in_flight = self.max_in_flight = 0

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and any(p.fullmatch(path) for p in ALLOWED)

    async def push(self, msg: object) -> None:
        for w in list(self.ws):
            await w.send_str(msg if isinstance(msg, str) else json.dumps(msg))

    async def drop_ws(self) -> None:
        for w in list(self.ws):
            await w.close()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-API-KEY") != self.key:
            return web.json_response({"error": "unauthorized", "name": "UNAUTHORIZED"}, status=401)
        p = request.path.removeprefix("/proxy/protect/integration")
        if p == "/v1/subscribe/events":
            w = web.WebSocketResponse()
            await w.prepare(request)
            self.ws.append(w)
            self.ws_connects += 1
            try:
                async for m in w:
                    self.ws_received.append(str(m.data))
            finally:
                self.ws.remove(w)
            return w
        if p == "/v1/meta/info":
            return web.json_response({"applicationVersion": "7.2.105"})
        if p == "/v1/cameras":
            return web.json_response(self.cameras)
        for name, rows in (("sensors", self.sensors), ("lights", self.lights), ("nvrs", self.nvrs), ("locks", self.locks), ("chimes", self.chimes)):
            if p == f"/v1/{name}":
                if name in self.missing:
                    return web.json_response({"error": "not found", "name": "NOT_FOUND"}, status=404)
                return web.json_response(rows)
        m = re.fullmatch(r"/v1/cameras/([^/]+)/(snapshot|rtsps-stream)", p)
        if m:
            cam = next((c for c in self.cameras if c["id"] == m.group(1)), None)
            if cam is None:
                return web.json_response({"error": "not found", "name": "NOT_FOUND"}, status=404)
            if m.group(2) == "snapshot":
                if cam["state"] != "CONNECTED":
                    return web.json_response({"error": "offline", "name": "SERVICE_UNAVAILABLE"}, status=503)
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
                try:
                    if self.snap_delay:
                        await asyncio.sleep(self.snap_delay)
                    if self.fail_next > 0:
                        self.fail_next -= 1
                        return web.json_response({"error": "Unexpected error", "name": "UNKNOWN_ERROR"}, status=500)
                finally:
                    self.in_flight -= 1
                return web.Response(body=self.picture, content_type="image/jpeg")
            return web.json_response(self.streams.get(cam["id"], {"high": None, "medium": None, "low": None, "package": None}))
        return web.Response(status=404)
