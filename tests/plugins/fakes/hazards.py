"""A fake USGS GeoJSON feed and NOAA SWPC JSON products (synthetic events at synthetic coordinates). GET only."""

from __future__ import annotations

import copy
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

T0_MS = 1_797_681_600_000  # 2026-12-19 12:00 UTC, the "now" of the tests, milliseconds
HOME = "10.0,20.0"  # synthetic location secret


def quake(qid: str, mag: float, lat: float, lon: float, minutes_ago: int, place: str, **props: Any) -> dict[str, Any]:
    return {"type": "Feature", "id": qid,
            "properties": {"mag": mag, "place": place, "time": T0_MS - minutes_ago * 60_000, "type": "earthquake",
                           "tsunami": 0, "alert": None, **props},
            "geometry": {"type": "Point", "coordinates": [lon, lat, 10.0]}}


def feed() -> dict[str, Any]:
    return {"type": "FeatureCollection", "metadata": {"generated": T0_MS},
            "features": [
                quake("ex1", 4.6, 10.5, 20.5, 30, "12 km SW of Exampleville"),   # ~78 km from HOME
                quake("ex2", 6.1, 11.0, 21.0, 90, "Example Ridge"),               # ~155 km
                quake("ex3", 5.5, -30.0, 100.0, 10, "Far Away Region"),           # worldwide only
                quake("ex4", 3.1, 10.1, 20.1, 5, "Tiny Town"),                    # below min magnitude
                {**quake("ex5", 4.9, 10.2, 20.2, 15, "Quarry Site"), "properties": {"mag": 4.9, "place": "Quarry Site",
                 "time": T0_MS, "type": "quarry blast"}},
                {"type": "Feature", "id": "bad", "properties": None},
            ]}


SCALES = {"-1": {"DateStamp": "2026-12-18", "TimeStamp": "12:00:00", "R": {"Scale": "1", "Text": "minor"},
                 "S": {"Scale": "0", "Text": "none"}, "G": {"Scale": "2", "Text": "moderate"}},
          "0": {"DateStamp": "2026-12-19", "TimeStamp": "12:00:00", "R": {"Scale": "0", "Text": "none"},
                "S": {"Scale": "0", "Text": "none"}, "G": {"Scale": "1", "Text": "minor"}}}

KP = [["time_tag", "Kp", "a_running", "station_count"],
      ["2026-12-19 06:00:00.000", "2.33", "9", "8"],
      ["2026-12-19 09:00:00.000", "5.33", "48", "8"],
      ["2026-12-19 03:00:00.000", "1.00", "4", "8"]]

ALERTS = [
    {"product_id": "ALTK05", "issue_datetime": "2026-12-19 08:12:34.123",
     "message": "Space Weather Message Code: ALTK05\r\nSerial Number: 99\r\n\r\nALERT: Geomagnetic K-index of 5\r\nThreshold Reached: x"},
    {"product_id": "WATA20", "issue_datetime": "2026-12-17 08:00:00.000", "message": "WATCH: old one"},
]


class FakeHazards(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, Any] = copy.deepcopy({"feed": feed(), "scales": SCALES, "kp": KP, "alerts": ALERTS})
        self.status: dict[str, int] = {}
        self.raw: dict[str, str] = {}

    def count(self, part: str) -> int:
        return sum(1 for _, p in self.requests if self._part(p.split("?")[0]) == part)

    @staticmethod
    def _part(path: str) -> str | None:
        if path.startswith("/earthquakes/feed/v1.0/summary/"):
            return "feed"
        return {"/products/noaa-scales.json": "scales", "/products/noaa-planetary-k-index.json": "kp",
                "/products/alerts.json": "alerts"}.get(path)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        part = self._part(request.path)
        if part is None:
            return web.Response(status=404)
        if part in self.status:
            return web.Response(status=self.status[part])
        if part in self.raw:
            return web.Response(text=self.raw[part], content_type="application/json")
        return web.json_response(self.docs[part])
