"""A fake api.weather.gov: /points and the two forecasts (synthetic data, grid XXX 1,2). Only GET is allowed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

ZONE = timezone(timedelta(hours=-5))
START = datetime(2026, 12, 17, 14, 0, tzinfo=ZONE)
TEXTS = ["Partly Sunny", "Mostly Cloudy", "Light Rain Likely", "Slight Chance Rain Showers then Mostly Sunny",
         "Showers And Thunderstorms", "Sunny", "Snow"]


def hourly(units: str, count: int = 72, start: datetime = START) -> dict[str, Any]:
    si = units == "si"
    rows = []
    for n in range(count):
        ts = start + timedelta(hours=n)
        rows.append({"number": n + 1, "name": "", "startTime": ts.isoformat(),
                     "endTime": (ts + timedelta(hours=1)).isoformat(), "isDaytime": 6 <= ts.hour < 18,
                     "temperature": 10 + n % 6 if si else 50 + n % 6, "temperatureUnit": "C" if si else "F",
                     "probabilityOfPrecipitation": {"unitCode": "wmoUnit:percent", "value": 20},
                     "dewpoint": {"unitCode": "wmoUnit:degC", "value": 5.0},
                     "relativeHumidity": {"unitCode": "wmoUnit:percent", "value": 70},
                     "windSpeed": "18 km/h" if si else "5 to 15 mph", "windDirection": "W",
                     "shortForecast": TEXTS[n % len(TEXTS)]})
    return {"type": "Feature", "properties": {"periods": rows}}


def twelve(units: str, evening: bool = False) -> dict[str, Any]:
    si = units == "si"
    day = START.replace(hour=6)
    plan = [("This Afternoon", day.replace(hour=14), True, 12), ("Tonight", day.replace(hour=18), False, 2)]
    for d in (1, 2):
        plan.append((f"Day {d}", day + timedelta(days=d), True, 12 + d))
        plan.append((f"Night {d}", day.replace(hour=18) + timedelta(days=d), False, 2 + d))
    if evening:  # late evening: today has only "Tonight" left
        plan = plan[1:]
    rows = [{"number": i + 1, "name": name, "startTime": ts.isoformat(), "isDaytime": is_day,
             "temperature": c if si else c * 9 // 5 + 32, "temperatureUnit": "C" if si else "F",
             "probabilityOfPrecipitation": {"unitCode": "wmoUnit:percent", "value": 10 * i if i < 10 else None},
             "windSpeed": "10 km/h", "windDirection": "N", "shortForecast": TEXTS[i % len(TEXTS)]}
            for i, (name, ts, is_day, c) in enumerate(plan)]
    return {"type": "Feature", "properties": {"periods": rows}}


class FakeNws(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status_override: int | None = None
        self.points_status = 200
        self.raw: str | None = None
        self.user_agents: list[str] = []
        self.evening = False
        self.first_hour = START
        self.forecast_path = "/gridpoints/XXX/1,2/forecast"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.user_agents.append(request.headers.get("User-Agent", ""))
        if request.path.startswith("/points/"):
            if self.points_status != 200:
                return web.json_response({"title": "Data Unavailable For Requested Point"}, status=self.points_status)
            # an absolute URL elsewhere: the plugin must keep to the configured server
            base = "https://forecast.example.com"
            return web.json_response({"properties": {"forecast": base + self.forecast_path,
                                                     "forecastHourly": base + self.forecast_path + "/hourly"}})
        if self.status_override:
            return web.Response(status=self.status_override)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/geo+json")
        units = request.query.get("units", "us")
        if request.path == "/gridpoints/XXX/1,2/forecast":
            return web.json_response(twelve(units, self.evening))
        if request.path == "/gridpoints/XXX/1,2/forecast/hourly":
            return web.json_response(hourly(units, start=self.first_hour))
        return web.json_response({"title": "not found"}, status=404)
