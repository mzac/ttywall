"""A fake HDHomeRun tuner (synthetic data). Only GET is answered; any other request is a violation."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeHdHomeRun(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.discover: dict[str, Any] = {
            "FriendlyName": "HDHomeRun Synthetic", "ModelNumber": "HDVR-4US", "FirmwareName": "hdhomerun_dvr_atsc",
            "FirmwareVersion": "20250101", "DeviceID": "10ABCDEF", "TunerCount": 4,
            "BaseURL": "http://192.0.2.50:80", "LineupURL": "http://192.0.2.50:80/lineup.json"}
        self.status: list[dict[str, Any]] = [
            {"Resource": "tuner0", "VctNumber": "5.1", "VctName": "KEX1", "Frequency": 539000000,
             "SignalStrengthPercent": 90, "SignalQualityPercent": 100, "SymbolQualityPercent": 100,
             "TargetIP": "192.0.2.77", "NetworkRate": 19392000},
            {"Resource": "tuner1"}, {"Resource": "tuner2"}, {"Resource": "tuner3"}]
        self.lineup: dict[str, Any] | None = {"ScanInProgress": 0, "ScanPossible": 1, "Source": "Antenna",
                                              "SourceList": ["Antenna", "Cable"]}
        self.raw: dict[str, str] = {}
        self.status_override: dict[str, int] = {}

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ("/discover.json", "/status.json", "/lineup_status.json")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if path in self.status_override:
            return web.Response(status=self.status_override[path])
        if path in self.raw:
            return web.Response(text=self.raw[path], content_type="application/json")
        if request.method != "GET":
            return web.Response(status=405)
        if path == "/discover.json":
            return web.json_response(self.discover)
        if path == "/status.json":
            return web.json_response(self.status)
        if path == "/lineup_status.json" and self.lineup is not None:
            return web.json_response(self.lineup)
        return web.Response(status=404)
