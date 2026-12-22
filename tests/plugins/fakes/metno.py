"""A fake MET Norway Locationforecast 2.0 compact (synthetic data, coordinates 0,0). Only GET is allowed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

START = datetime(2026, 12, 17, 14, 0, tzinfo=timezone.utc)
SYMBOLS = ["partlycloudy_day", "cloudy", "lightrain", "rainshowers_night", "heavyrainandthunder", "clearsky_day", "snow"]


def compact(hours: int = 72, overlap: bool = False) -> dict[str, Any]:
    rows = []
    for n in range(hours):
        ts = START + timedelta(hours=n)
        d: dict[str, Any] = {"instant": {"details": {
            "air_temperature": 10.0 + (n % 6) - n // 12, "air_pressure_at_sea_level": 1016.0 - n * 0.1,
            "relative_humidity": 70.0, "dew_point_temperature": 5.0, "wind_speed": 5.0, "wind_from_direction": 270.0,
            "cloud_area_fraction": 40.0}}}
        if n < 60:
            d["next_1_hours"] = {"summary": {"symbol_code": SYMBOLS[n % len(SYMBOLS)]},
                                 "details": {"precipitation_amount": 0.5}}
        if n % 6 == 0 or (overlap and n >= 60):  # overlap: hourly rows with only a 6-hour period (they overlap)
            d["next_6_hours"] = {"summary": {"symbol_code": SYMBOLS[(n // 6) % len(SYMBOLS)]},
                                 "details": {"precipitation_amount": 1.0, "probability_of_precipitation": 30}}
            if n >= 60:
                d["next_6_hours"]["details"].update(air_temperature_max=12.5, air_temperature_min=-3.5)
        rows.append({"time": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "data": d})
    return {"type": "Feature", "properties": {"meta": {"units": {}}, "timeseries": rows}}


REDIRECT_TARGET = "/weatherapi/locationforecast/2.0/compact?lat=12.3456&lon=65.4321"


class FakeMetNo(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status_override: int | None = None
        self.raw: str | None = None
        self.status: int = 200
        self.user_agents: list[str] = []
        self.hours = 72
        self.overlap = False
        self.redirect = False

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.user_agents.append(request.headers.get("User-Agent", ""))
        if request.path != "/weatherapi/locationforecast/2.0/compact":
            return web.json_response({"error": "not found"}, status=404)
        if self.redirect:
            # A fixed target (not the request's own URL, code scanning 41) that still carries a place,
            # so the redirect-loop test can check the place does not leak into the error.
            raise web.HTTPFound(REDIRECT_TARGET)
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        return web.json_response(compact(self.hours, self.overlap), status=self.status)
