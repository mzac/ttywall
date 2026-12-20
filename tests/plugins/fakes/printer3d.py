"""Fake Moonraker and OctoPrint (synthetic data). Only GET is allowed; anything else is a violation."""

from __future__ import annotations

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

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.key is not None and request.headers.get("X-Api-Key") != self.key:
            return web.json_response({"error": {"code": 401, "message": "Unauthorized"}}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        if request.path == "/server/info":
            return web.json_response({"result": {"klippy_connected": self.klippy != "disconnected",
                                                 "klippy_state": self.klippy, "moonraker_version": "v0.9.3"}})
        if request.path == "/printer/objects/query":
            return web.json_response({"result": {"eventtime": 1.0, "status": {
                "print_stats": self.print_stats, "display_status": {"progress": self.progress, "message": None},
                "virtual_sdcard": {"progress": self.progress}, "extruder": self.extruder, "heater_bed": self.bed,
                "webhooks": {"state": self.webhooks, "state_message": self.webhooks_message}}}})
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
