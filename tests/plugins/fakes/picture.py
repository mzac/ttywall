"""Fake picture services: the EPIC list and archive, the GOES full-disk files and a picture of one's own. All pictures
are drawn here. GET and HEAD only."""

from __future__ import annotations

import asyncio
import io
from typing import Any

from aiohttp import web
from PIL import Image

from tests.plugins.fakes.base import FakeBase


def jpeg(w: int = 64, h: int = 64, colour: tuple = (20, 60, 120), fmt: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(out, fmt)
    return out.getvalue()


EPIC = [{"image": f"epic_1b_2026122000{n:02d}00", "date": f"2026-12-20 {n * 2:02d}:13:03",
         "centroid_coordinates": {"lat": -23.5, "lon": 180.0 - n * 30}} for n in range(5)]


class FakePicture(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.list: Any = list(EPIC)
        self.body = jpeg()
        self.modified = "Tue, 22 Dec 2026 21:20:00 GMT"
        self.head_status = 200
        self.slow = 0.0                         # seconds before an answer
        self.redirect = ""                      # /own redirects here
        self.asked: list[tuple[str, str]] = []
        self.headers: list[dict[str, str]] = []

    def allowed(self, method: str, path: str) -> bool:
        return method in ("GET", "HEAD")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.asked.append((request.method, path))
        self.headers.append(dict(request.headers))
        if self.slow:
            await asyncio.sleep(self.slow)
        if self.status != 200:
            return web.Response(status=self.status)
        if request.method == "HEAD" and self.head_status != 200:
            return web.Response(status=self.head_status)
        if path == "/api/natural":
            if isinstance(self.list, str):
                return web.Response(text=self.list)
            return web.json_response(self.list)
        if path == "/own" and self.redirect:
            return web.Response(status=302, headers={"Location": self.redirect})
        if path == "/loop":
            return web.Response(status=302, headers={"Location": "/loop"})
        headers = {"Last-Modified": self.modified} if self.modified else {}
        return web.Response(body=self.body, content_type="image/jpeg", headers=headers)
