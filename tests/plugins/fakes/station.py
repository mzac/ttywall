"""Fake local weather stations: an Ecowitt gateway (``/get_livedata_info``) and a Davis WeatherLink Live
(``/v1/current_conditions``), shaped after Davis' published document and open
implementations of the Ecowitt API, synthetic values. Only GET."""

from __future__ import annotations

import copy
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

ECOWITT = {
    "common_list": [
        {"id": "0x02", "val": "68.0", "unit": "F"}, {"id": "0x07", "val": "65%"},
        {"id": "3", "val": "68.0", "unit": "F"}, {"id": "0x03", "val": "55.4", "unit": "F", "battery": "0"},
        {"id": "0x04", "val": "68.0", "unit": "F"}, {"id": "0x0B", "val": "10.00mph"},
        {"id": "0x0C", "val": "20.00mph"}, {"id": "0x19", "val": "25.00mph"}, {"id": "0x15", "val": "350.00w/m2"},
        {"id": "0x17", "val": "3"}, {"id": "0x0A", "val": "270", "battery": "5"}],
    "rain": [{"id": "0x0D", "val": "0.00in"}, {"id": "0x0E", "val": "0.10in/Hr"}, {"id": "0x10", "val": "0.50in"},
             {"id": "0x11", "val": "0.70in"}, {"id": "0x12", "val": "2.00in"}, {"id": "0x13", "val": "20.00in"}],
    "piezoRain": [{"id": "0x0E", "val": "0.20in/Hr"}, {"id": "0x10", "val": "1.00in"}],
    "wh25": [{"intemp": "71.6", "unit": "F", "inhumi": "45%", "abs": "29.00inHg", "rel": "29.92inHg"}],
    "lightning": [{"distance": "20km", "date": "2026-12-17T09:30:00", "timestamp": "12/17/2026 09:30:00",
                   "count": "2", "battery": "5"}],
}

# metric gateway settings: the same values in other units, and a sensor that dropped out
ECOWITT_METRIC = {
    "common_list": [
        {"id": "0x02", "val": "20.0", "unit": "C"}, {"id": "0x07", "val": "65%"}, {"id": "0x0B", "val": "5.0 m/s"},
        {"id": "0x0C", "val": "BFT"}, {"id": "0x15", "val": "12.0 Klux"}, {"id": "0x0A", "val": "--"}],
    "wh25": [{"intemp": "22.0", "unit": "C", "inhumi": "45%", "abs": "982.0 hPa", "rel": "1013.2 hPa"}],
}

WLL = {"data": {"did": "001D0A000000", "ts": 1797500000, "conditions": [
    {"lsid": 1, "data_structure_type": 1, "txid": 1, "temp": 68.0, "hum": 65.0, "dew_point": 55.4,
     "thw_index": 68.0, "wind_speed_avg_last_2_min": 10.0, "wind_dir_scalar_avg_last_2_min": 270,
     "wind_speed_hi_last_2_min": 20.0, "rain_size": 2, "rain_rate_last": 5, "rainfall_daily": 63,
     "rainfall_monthly": 100, "rainfall_year": 1000, "solar_rad": 350, "uv_index": 3.0},
    {"lsid": 2, "data_structure_type": 3, "bar_sea_level": 29.92, "bar_trend": -0.03, "bar_absolute": 29.0},
    {"lsid": 3, "data_structure_type": 4, "temp_in": 71.6, "hum_in": 45.0}]}, "error": None}


class FakeStation(FakeBase):
    def __init__(self, path: str, body: Any) -> None:
        super().__init__()
        self.path, self.body = path, copy.deepcopy(body)
        self.status = 200
        self.raw: str | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != self.path:
            return web.Response(status=404)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json", status=self.status)
        return web.json_response(self.body, status=self.status)
