"""A fake exampled for tests: serves fixtures/status.json, records every request."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "status.json"


class FakeExampled:
    def __init__(self, api_key: str = "synthetic-key-0001") -> None:
        self.api_key = api_key
        self.body: dict[str, Any] = json.loads(FIXTURE.read_text())
        self.requests: list[tuple[str, str]] = []
        self.raw: str | None = None  # answer with this text instead (malformed answers)
        self.server: TestServer | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.server = TestServer(app)
        await self.server.start_server()
        return f"http://127.0.0.1:{self.server.port}"

    async def stop(self) -> None:
        if self.server is not None:
            await self.server.close()
            self.server = None

    def set_state(self, name: str, state: str, detail: str = "") -> None:
        for s in self.body["services"]:
            if s["name"] == name:
                s["state"], s["detail"] = state, detail

    @property
    def violations(self) -> list[tuple[str, str]]:
        """Every request that was not a GET: a read-only plugin must never cause one."""
        return [r for r in self.requests if r[0] != "GET"]

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, request.path))
        if request.headers.get("Authorization") != f"Bearer {self.api_key}":
            return web.json_response({"error": "unauthorized"}, status=401)
        if request.path != "/api/status":
            return web.json_response({"error": "not found"}, status=404)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        return web.json_response(copy.deepcopy(self.body))
