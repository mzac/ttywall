"""A fake Frigate (synthetic data). Only GET /api/stats, /api/config and /api/version are allowed."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

ALLOWED = {"/api/stats", "/api/config", "/api/version"}


def cam(fps: float = 5.0, det: float = 0.5) -> dict[str, Any]:
    return {"camera_fps": fps, "process_fps": fps, "skipped_fps": 0.0, "detection_fps": det, "detection_enabled": 1,
            "pid": 101, "capture_pid": 102, "ffmpeg_pid": 103}


class FakeFrigate(FakeBase):
    def __init__(self, token: str | None = None, header: str = "Authorization") -> None:
        super().__init__()
        self.token, self.header = token, header
        self.cameras: dict[str, Any] = {"front": cam(), "garage": cam(10.0)}
        self.detectors: dict[str, Any] = {"coral": {"inference_speed": 8.5, "detection_start": 0.0, "pid": 7}}
        self.storage: dict[str, Any] = {"/media/frigate/recordings": {"total": 1_000_000.0, "used": 400_000.0,
                                                                      "free": 600_000.0, "mount_type": "ext4"}}
        self.disabled: set[str] = set()
        self.raw: str | None = None
        self.status_override: int | None = None
        self.config_status = 200

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ALLOWED

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None:
            want = f"Bearer {self.token}" if self.header == "Authorization" else self.token
            if request.headers.get(self.header) != want:
                return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path == "/api/stats":
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.json_response({"cameras": self.cameras, "detectors": self.detectors, "detection_fps": 1.0,
                                      "service": {"version": "0.14.1-synthetic", "uptime": 86400,
                                                  "storage": self.storage, "temperatures": {}}})
        if request.path == "/api/config":
            if self.config_status != 200:
                return web.Response(status=self.config_status)
            return web.json_response({"cameras": {n: {"enabled": n not in self.disabled} for n in self.cameras}})
        if request.path == "/api/version":
            return web.Response(text="0.14.1-synthetic\n")
        return web.json_response({"error": "not found"}, status=404)
