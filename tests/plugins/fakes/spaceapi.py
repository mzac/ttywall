"""A fake SpaceAPI endpoint: an invented space, schema versions 13 to 15. Records requests; anything but GET of the
document is a violation."""
from __future__ import annotations

import json
from typing import Any

from aiohttp import web

CHANGED = 1_800_000_000 - 5400
PEOPLE = ("J. Example", "Sample Person")        # must never be read, shown or logged


def document(version: str = "15", open_: bool | None = True) -> dict[str, Any]:
    state: dict[str, Any] = {"lastchange": CHANGED, "message": "Open evening until 22:00", "trigger_person": PEOPLE[0]}
    if open_ is not None:
        state["open"] = open_
    head = {"api": "0.13"} if version == "13" else {"api_compatibility": [version]}
    return {**head, "space": "The Tool Shed", "url": "https://example.com/",
            "location": {"lat": 12.3456789, "lon": -36.9876543, "address": "1 Example Lane", "timezone": "Europe/Berlin"},
            "contact": {"email": "door@example.com"}, "state": state,
            "sensors": {"temperature": [{"value": 20.5, "unit": "°C", "location": "bench room"}],
                        "people_now_present": [{"value": 3, "names": list(PEOPLE)}]},
            "events": [{"name": PEOPLE[1], "type": "check-in", "timestamp": CHANGED + 60},
                       {"name": "Laser cutter", "type": "job finished", "timestamp": CHANGED + 120},
                       {"name": PEOPLE[0], "type": "check-out", "timestamp": CHANGED + 180}]}


class Fake:
    def __init__(self) -> None:
        self.doc: Any = document()
        self.status = 0
        self.garbage = False
        self.requests: list[tuple[str, str]] = []
        self.violations: list[str] = []
        self.url = ""
        self.runner: web.AppRunner | None = None

    async def _handle(self, request: web.Request) -> web.Response:
        self.requests.append((request.method, request.path))
        if request.method != "GET" or request.path != "/spaceapi.json":
            self.violations.append(f"{request.method} {request.path}")
            return web.Response(status=405)
        if self.status:
            return web.Response(status=self.status)
        return web.Response(text="<html>" if self.garbage else json.dumps(self.doc), content_type="application/json")

    async def start(self) -> "Fake":
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = self.runner.addresses[0][1]
        self.url = f"http://127.0.0.1:{port}/spaceapi.json"
        return self

    async def close(self) -> None:
        if self.runner:
            await self.runner.cleanup()
