"""A fake tailscaled LocalAPI on a Unix socket (fixtures/tailscaled_status.json, synthetic data).

It records every request; anything but ``GET /localapi/v0/status`` with the LocalAPI's Host header is a violation.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "tailscaled_status.json"


class FakeTailscaled:
    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path
        self.data: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.requests: list[tuple[str, str]] = []
        self.violations: list[str] = []
        self.status_override: int | None = None
        self.raw: str | None = None
        self.delay = 0.0
        self._runner: web.AppRunner | None = None

    def peer(self, host: str) -> dict[str, Any]:
        return next(p for p in self.data["Peer"].values() if p["HostName"] == host)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.UnixSite(self._runner, self.socket_path).start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, request.path_qs))
        if (request.method != "GET" or request.path_qs != "/localapi/v0/status"
                or request.host != "local-tailscaled.sock" or "Origin" in request.headers
                or "Referer" in request.headers):
            self.violations.append(f"{request.method} {request.path_qs} host={request.host}")
            return web.Response(status=403, text="invalid localapi request")
        await asyncio.sleep(self.delay)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        return web.json_response(copy.deepcopy(self.data))
