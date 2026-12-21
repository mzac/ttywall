"""Fake Jellyfin and Plex servers (synthetic titles and users only)."""

from __future__ import annotations

from aiohttp import web

from .base import FakeBase


class FakeJellyfin(FakeBase):
    def __init__(self, key: str = "synthetic-jf-key-0001") -> None:
        super().__init__()
        self.key = key
        self.sessions: list[dict] = []
        self.raw: str | None = None

    def play(self, sid: str, user: str, device: str, name: str, series: str = "", paused: bool = False,
             transcode: bool = False) -> None:
        s = {"Id": sid, "UserName": user, "DeviceName": device, "Client": "Jellyfin Web",
             "NowPlayingItem": {"Name": name, **({"SeriesName": series} if series else {})},
             "PlayState": {"IsPaused": paused}}
        if transcode:
            s["TranscodingInfo"] = {"IsVideoDirect": False, "IsAudioDirect": True}
        self.sessions.append(s)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Emby-Token") != self.key:
            return web.json_response({"error": "Unauthorized"}, status=401)
        if request.path == "/System/Info":
            return web.json_response({"ServerName": "node1", "Version": "10.9.0"})
        if request.path == "/Sessions":
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            # an idle client is listed too, without NowPlayingItem
            return web.json_response([*self.sessions, {"Id": "idle", "UserName": "idle-user", "DeviceName": "Tablet"}])
        return web.json_response({}, status=404)


class FakePlex(FakeBase):
    def __init__(self, token: str = "synthetic-plex-token-01") -> None:
        super().__init__()
        self.token = token
        self.meta: list[dict] = []
        self.raw: str | None = None

    def play(self, sid: str, user: str, device: str, title: str, show: str = "", state: str = "playing",
             transcode: bool = False) -> None:
        m = {"title": title, "User": {"title": user}, "Player": {"title": device, "product": "Plex Web", "state": state},
             "Session": {"id": sid}}
        if show:
            m["grandparentTitle"] = show
        if transcode:
            m["TranscodeSession"] = {"videoDecision": "transcode", "audioDecision": "copy"}
        self.meta.append(m)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/identity":
            return web.json_response({"MediaContainer": {"version": "1.41.3.9314-a0bfb8370"}})
        if request.headers.get("X-Plex-Token") != self.token:
            return web.Response(status=401, text="Unauthorized")
        if request.path == "/status/sessions":
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            mc = {"size": len(self.meta), **({"Metadata": self.meta} if self.meta else {})}
            return web.json_response({"MediaContainer": mc})
        return web.json_response({}, status=404)
