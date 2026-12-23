"""Fakes of the sources of ``skycast``: Open-Meteo (forecast and air quality), 7Timer ASTRO and GeoMet point queries.
All data is invented: an imaginary night, clear until 03:00 UTC with dew from 03:00, then cloud. GET only."""

from __future__ import annotations

import calendar
import time
from datetime import datetime, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2027, 2, 10, 16, 40, tzinfo=timezone.utc).timestamp()
HOUR = 3600


def at(hour: float) -> tuple[float, float, float, float, float]:
    """(cloud %, wind km/h, temperature C, dew point C, jet km/h) of an hour of the day."""
    h = hour % 24
    if 3 <= h < 8:
        cloud, margin = 20 + (h - 3) * 15, 0.8
    elif 18 <= h or h < 3:
        cloud, margin = 5, 3.0
    else:
        cloud, margin = 40, 6.0
    return cloud, 5 + (h % 4), 2.0, 2.0 - margin, 110.0


class FakeSkycast(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.now = NOW
        self.status: dict[str, int] = {}       # "forecast" | "air" | "7timer" | "geomet" -> forced HTTP status
        self.raw: dict[str, str] = {}          # the same -> forced body
        self.covered = True                    # GeoMet: the place is inside its area
        self.user_agents: list[str] = []
        self.queries: dict[str, list[dict[str, str]]] = {}

    def hosts(self) -> dict[str, str]:
        return {"forecast": self.url, "air": self.url, "customer_forecast": f"{self.url}/customer",
                "customer_air": f"{self.url}/customer", "7timer": self.url, "geomet": self.url}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.user_agents.append(request.headers.get("User-Agent", ""))
        path = request.path.removeprefix("/customer")
        what = {"/v1/forecast": "forecast", "/v1/air-quality": "air", "/bin/astro.php": "7timer",
                "/geomet": "geomet"}.get(path)
        if what is None:
            return web.Response(status=404)
        self.queries.setdefault(what, []).append(dict(request.query))
        if what in self.status:
            return web.Response(status=self.status[what], text=self.raw.get(what, ""))
        if what in self.raw:
            return web.Response(text=self.raw[what], content_type="application/json")
        return getattr(self, "_" + what.replace("7timer", "seventimer"))(request)

    def _times(self, request: web.Request) -> list[int]:
        first = int(self.now // HOUR) * HOUR - int(request.query["past_hours"]) * HOUR
        return [first + i * HOUR for i in range(int(request.query["past_hours"]) + int(request.query["forecast_hours"]))]

    def _forecast(self, request: web.Request) -> web.StreamResponse:
        times = self._times(request)
        rows = [at(t / HOUR) for t in times]
        hourly: dict[str, Any] = {
            "time": times, "cloud_cover": [r[0] for r in rows], "cloud_cover_low": [r[0] // 2 for r in rows],
            "cloud_cover_mid": [0 for _ in rows], "cloud_cover_high": [r[0] for r in rows],
            "temperature_2m": [r[2] for r in rows], "dew_point_2m": [r[3] for r in rows],
            "relative_humidity_2m": [80 for _ in rows], "wind_speed_10m": [r[1] for r in rows],
            "wind_gusts_10m": [r[1] * 2 for r in rows], "wind_speed_250hPa": [r[4] for r in rows]}
        return web.json_response({"latitude": 12.375, "longitude": -65.375, "hourly": hourly})

    def _air(self, request: web.Request) -> web.StreamResponse:
        times = self._times(request)
        return web.json_response({"hourly": {"time": times, "aerosol_optical_depth": [0.06 for _ in times]}})

    def _seventimer(self, request: web.Request) -> web.StreamResponse:
        init = (int(self.now // HOUR) - 4) // 6 * 6 * HOUR
        series = [{"timepoint": p, "cloudcover": 1, "seeing": 3 + (p // 3) % 3, "transparency": 2 if p != 12 else -9999}
                  for p in range(3, 75, 3)]
        return web.json_response({"product": "astro", "init": time.strftime("%Y%m%d%H", time.gmtime(init)),
                                  "dataseries": series})

    def _geomet(self, request: web.Request) -> web.StreamResponse:
        if not self.covered:
            return web.Response(text="{\n\n}", content_type="application/json")
        t = calendar.timegm(time.strptime(request.query["time"], "%Y-%m-%dT%H:%M:%SZ"))
        if t > self.now + 72 * HOUR:
            return web.Response(text='<?xml version="1.0"?><ServiceExceptionReport><ServiceException code="NoMatch" '
                                     'locator="time">time outside valid hours</ServiceException>'
                                     "</ServiceExceptionReport>", content_type="text/xml")
        value = 4 if request.query["layers"].endswith("SeeingIndex") else 5
        return web.json_response({"type": "FeatureCollection", "features": [{"properties": {"value": value}}]})
