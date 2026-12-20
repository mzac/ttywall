"""A fake rtl_433 HTTP server: /stream answers the lines it was given, then keeps the connection open."""

from __future__ import annotations

import asyncio

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeRtl433Http(FakeBase):
    def __init__(self, lines: list[str], hold: bool = True) -> None:
        super().__init__()
        self.lines, self.hold = lines, hold

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/stream":
            return web.Response(status=404)
        resp = web.StreamResponse(headers={"Content-Type": "application/json"})
        await resp.prepare(request)
        for ln in self.lines:
            await resp.write((ln + "\n").encode())
        while self.hold:
            await asyncio.sleep(0.05)
            try:
                await resp.write(b"\n")
            except ConnectionError:
                break
        return resp
