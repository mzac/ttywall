"""Fake Moonraker and OctoPrint (synthetic data). Only GET is allowed; anything else is a violation."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeMoonraker(FakeBase):
    def __init__(self, key: str | None = None) -> None:
        super().__init__()
        self.key = key  # None: trusted client, no key needed
        self.klippy = "ready"
        self.webhooks = "ready"
        self.webhooks_message = ""
        self.print_stats: dict[str, Any] = {"state": "printing", "filename": "benchy_0.2mm.gcode", "print_duration": 1800.0,
                                            "message": "", "info": {"current_layer": 40, "total_layer": 160}}
        self.progress = 0.25
        self.extruder = {"temperature": 214.8, "target": 215.0}
        self.bed = {"temperature": 60.1, "target": 60.0}
        self.raw: str | None = None
        self.status_override: int | None = None
        self.websocket = False          # True: /websocket speaks JSON-RPC; else it is a 404 like any unknown path
        self.sent: list[str] = []       # the methods received on the websocket
        self.sockets: list[web.WebSocketResponse] = []
        self.silent = False             # receive, never answer

    def _status(self) -> dict[str, Any]:
        return {"print_stats": self.print_stats, "display_status": {"progress": self.progress, "message": None},
                "virtual_sdcard": {"progress": self.progress}, "extruder": self.extruder, "heater_bed": self.bed,
                "webhooks": {"state": self.webhooks, "state_message": self.webhooks_message}}

    def _info(self) -> dict[str, Any]:
        return {"klippy_connected": self.klippy != "disconnected", "klippy_state": self.klippy,
                "moonraker_version": "v0.9.3"}

    async def notify(self, method: str, params: list[Any] | None = None) -> None:
        for ws in self.sockets:
            if not ws.closed:
                await ws.send_json({"jsonrpc": "2.0", "method": method, "params": params or []})

    async def drop(self) -> None:
        for ws in self.sockets:
            await ws.close()

    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        async for msg in ws:
            doc = json.loads(msg.data)
            self.sent.append(doc["method"])
            if doc["method"] not in ("server.info", "printer.objects.subscribe"):
                self.violations.append(("WS", doc["method"]))
            if self.silent:
                continue
            result = self._info() if doc["method"] == "server.info" else {"eventtime": 1.0, "status": self._status()}
            await ws.send_json({"jsonrpc": "2.0", "result": result, "id": doc["id"]})
        return ws

    async def stop(self) -> None:
        await asyncio.gather(*(ws.close() for ws in self.sockets), return_exceptions=True)
        await super().stop()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("X-Api-Key") != self.key:
            return web.json_response({"error": {"code": 401, "message": "Unauthorized"}}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/websocket" and self.websocket:
            return await self._websocket(request)
        if request.path == "/server/info":
            return web.json_response({"result": self._info()})
        if request.path == "/printer/objects/query":
            return web.json_response({"result": {"eventtime": 1.0, "status": self._status()}})
        return web.json_response({"error": "not found"}, status=404)


class FakeOctoPrint(FakeBase):
    def __init__(self, key: str = "synthetic-octoprint-key-0001") -> None:
        super().__init__()
        self.key = key
        self.job_state = "Printing"
        self.completion: float | None = 42.0
        self.print_time = 1200.0
        self.time_left: float | None = 1650.0
        self.flags = {"operational": True, "printing": True, "paused": False, "error": False, "closedOrError": False,
                      "ready": False}
        self.temps = {"tool0": {"actual": 209.7, "target": 210.0}, "bed": {"actual": 55.0, "target": 55.0}}
        self.connected = True
        self.raw: str | None = None
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Api-Key") != self.key:
            return web.Response(text="Invalid API key", status=403)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/api/job":
            return web.json_response({"state": self.job_state, "job": {"file": {"name": "benchy.gcode", "display": "benchy.gcode"},
                                                                       "estimatedPrintTime": 2900.0},
                                      "progress": {"completion": self.completion, "printTime": self.print_time,
                                                   "printTimeLeft": self.time_left}})
        if request.path == "/api/printer":
            if not self.connected:
                return web.Response(text="Printer is not operational", status=409)
            return web.json_response({"temperature": self.temps, "state": {"text": self.job_state, "flags": self.flags}})
        return web.json_response({"error": "not found"}, status=404)
