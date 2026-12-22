"""A fake CelesTrak GP service (synthetic circular orbits, OMM JSON). GET only."""

from __future__ import annotations

import time
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

T0 = 1_800_000_000.0  # the "now" of the tests (2027-01-15 08:00 UTC)
HOME = "0.0,0.0"  # synthetic observer


def omm(name: str, norad: int, incl: float, raan: float, anomaly: float, mean_motion: float = 15.5,
        epoch: float = T0 - 3600.0) -> dict[str, Any]:
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch))
    return {"OBJECT_NAME": name, "OBJECT_ID": f"2000-{norad % 1000:03d}A", "EPOCH": iso, "MEAN_MOTION": mean_motion,
            "ECCENTRICITY": 0.0002, "INCLINATION": incl, "RA_OF_ASC_NODE": raan, "ARG_OF_PERICENTER": 90.0,
            "MEAN_ANOMALY": anomaly, "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U", "NORAD_CAT_ID": norad,
            "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 1000, "BSTAR": 0.0001, "MEAN_MOTION_DOT": 0.0001,
            "MEAN_MOTION_DDOT": 0}


def groups() -> dict[str, list[dict[str, Any]]]:
    stations = [omm("ISS (EXAMPLE)", 25544, 51.64, 30.0, 10.0), omm("EXAMPLE STATION B", 48274, 41.5, 120.0, 200.0)]
    weather = [omm("EXAMPLE WX 1", 33591, 99.0, 60.0, 90.0, 14.1), omm("EXAMPLE WX 2", 43013, 98.7, 250.0, 300.0, 14.2)]
    return {"stations": stations, "weather": weather, "huge": [omm(f"BIG {i}", 60000 + i, 53.0, i, i) for i in range(150)]}


class FakeCelestrak(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.groups = groups()
        self.status: int | None = None
        self.raw: str | None = None

    def count(self) -> int:
        return len(self.requests)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/NORAD/elements/gp.php":
            return web.Response(status=404)
        if self.status:
            return web.Response(status=self.status)
        if self.raw is not None:
            return web.Response(text=self.raw)
        q = request.query
        if "GROUP" in q:
            if q["GROUP"] not in self.groups:
                return web.Response(text="No GP data found")
            return web.json_response(self.groups[q["GROUP"]])
        if "CATNR" in q:
            allrecs = [r for g in self.groups.values() for r in g]
            return web.json_response([r for r in allrecs if str(r["NORAD_CAT_ID"]) == q["CATNR"]])
        return web.Response(status=400)
