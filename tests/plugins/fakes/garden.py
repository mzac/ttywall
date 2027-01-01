"""Fake Open-Meteo of the ``garden`` source: forecast and archive with invented numbers, GET only. The same generator
makes the picture data of the Field and garden page."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2027, 5, 12, 17, 20, tzinfo=timezone.utc).timestamp()
TODAY = date(2027, 5, 12)
TEMPS = {"soil_temperature_6cm": 15.8, "soil_temperature_18cm": 13.1, "soil_temperature_54cm": 11.4}
MOIST = {"soil_moisture_0_to_1cm": 0.13, "soil_moisture_1_to_3cm": 0.13, "soil_moisture_3_to_9cm": 0.16,
         "soil_moisture_9_to_27cm": 0.24, "soil_moisture_27_to_81cm": 0.32}
RAIN = (0.0, 3.2, 0.8, 0.0, 0.0, 0.0, 0.0)              # the last seven days, today last
ET = (2.6, 1.9, 2.4, 3.3, 3.6, 3.8, 3.4)
SEASON = date(2027, 3, 1)


def epoch(d: date, hour: float = 0) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() + hour * 3600)


def air(t: float, night_low: float = 4.0) -> float:
    """18:00 of the first evening 13.5 degrees, the lowest at 05:30, then up again."""
    h = (t - epoch(TODAY, 18)) / 3600
    if h <= 0:
        return 14.2 - 0.7 * max(0.0, h + 0.7)
    if h <= 11.5:
        return night_low + (13.5 - night_low) * (math.cos(math.pi * h / 11.5) + 1) / 2
    if h < 20:
        return night_low + 11.0 * (h - 11.5) / 8.5
    return 13.0 + 3.0 * math.sin((h - 20) / 24 * 2 * math.pi)


def hour_values(t: int, night_low: float) -> dict[str, float]:
    a = air(t, night_low)
    h = (t - epoch(TODAY, 18)) / 3600
    dew = 3.0 * math.sin(math.pi * min(1.0, max(0.0, h / 14)))
    ahead = round((t - epoch(TODAY, 17)) / 3600)
    # the sum of the hour before the time, as Open-Meteo states it
    rain = {29: 0.4, 30: 1.2, 31: 2.1, 32: 1.6, 33: 0.6, 34: 0.2}.get(ahead, 0.0)
    hod = (t % 86400) / 3600
    wind = round(4 + 9 * max(0.0, math.sin((hod - 7) / 12 * math.pi)) + (4 if ahead > 26 else 0)
                 + 1.5 * math.sin(ahead * 1.7))
    return {"temperature_2m": round(a, 1), "precipitation": rain, "wind_speed_10m": float(max(2, wind)),
            "soil_temperature_0cm": round(a - dew, 1), **TEMPS, **MOIST}


def curve(k: int, days: int, power: float) -> float:
    return 412.0 * ((k + 1) / days) ** power


def day_temps(d: date) -> tuple[float, float]:
    """(max, min) with equal values, so that a day's degree days above 5 are their distance from 5: this season reaches
    412 on 12 May, last year's 9 days later."""
    if d >= SEASON - timedelta(days=5):
        start, days, power = SEASON, 73, 1.75
    else:
        start, days, power = date(2026, 3, 1), 82, 1.9
    k = (d - start).days
    inc = curve(k, days, power) - (curve(k - 1, days, power) if k > 0 else 0.0) if k >= 0 else 0.0
    return 5.0 + inc, 5.0 + inc


def forecast(hourly: list[str], daily: list[str], past_days: int, forecast_days: int, today: date = TODAY,
             night_low: float = 4.0) -> dict[str, Any]:
    first = today - timedelta(days=past_days)
    days = [first + timedelta(days=i) for i in range(past_days + forecast_days)]
    times = [epoch(days[0]) + 3600 * i for i in range(24 * len(days))]
    rows = [hour_values(t, night_low) for t in times]
    table: dict[str, list[Any]] = {n: [] for n in daily}
    for d in days:
        back = (today - d).days
        hi, lo = day_temps(d)
        values = {"temperature_2m_max": hi, "temperature_2m_min": lo,
                  "precipitation_sum": RAIN[6 - back] if 0 <= back <= 6 else 0.0,
                  "et0_fao_evapotranspiration": ET[6 - back] if 0 <= back <= 6 else 3.0,
                  "sunrise": epoch(d, 5.25), "sunset": epoch(d, 20.75)}
        for n in daily:
            table[n].append(values[n])
    return {"timezone": "UTC", "utc_offset_seconds": 0, "current": {"temperature_2m": 14.2},
            "hourly": {"time": times, **{n: [r[n] for r in rows] for n in hourly}},
            "daily": {"time": [epoch(d) for d in days], **table}}


def archive(start: date, end: date) -> dict[str, Any]:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return {"daily": {"time": [d.isoformat() for d in days],
                      "temperature_2m_max": [day_temps(d)[0] for d in days],
                      "temperature_2m_min": [day_temps(d)[1] for d in days]}}


class FakeGarden(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.today = TODAY
        self.night_low = 4.0
        self.status = 200
        self.archive_status = 200
        self.reject_key = False
        self.body: Any = None           # raw text instead of the forecast
        self.queries: list[dict[str, str]] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        q = dict(request.query)
        self.queries.append({**q, "path": request.path})
        status = self.archive_status if request.path == "/v1/archive" else self.status
        if status != 200:
            reason = "The supplied API key is invalid" if self.reject_key else f"bad latitude {q.get('latitude')}"
            return web.json_response({"error": True, "reason": reason}, status=status)
        if request.path == "/v1/archive":
            return web.json_response(archive(date.fromisoformat(q["start_date"]), date.fromisoformat(q["end_date"])))
        if self.body is not None:
            return web.Response(text=self.body, content_type="application/json")
        return web.json_response(forecast(q["hourly"].split(","), q["daily"].split(","), int(q["past_days"]),
                                          int(q["forecast_days"]), self.today, self.night_low))
