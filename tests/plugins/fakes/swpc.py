"""A fake NOAA SWPC with the five products of the ``hfprop`` extras (synthetic values, dated at ``at``)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from aiohttp import web

from tests.plugins.fakes.base import FakeBase
from tests.plugins.harness import T0


def documents(at: float = T0) -> dict[str, str]:
    now = datetime.fromtimestamp(at, timezone.utc)
    iso = f"{now:%Y-%m-%dT%H:%M:%S}"
    day = now - timedelta(days=1)
    row = lambda t, flux, energy="0.1-0.8nm": {"time_tag": f"{t:%Y-%m-%dT%H:%M:%SZ}", "flux": flux, "energy": energy}
    return {
        "/json/f107_cm_flux.json": json.dumps([
            {"time_tag": iso, "flux": 150.0, "reporting_schedule": "Morning", "ninety_day_mean": None},
            {"time_tag": f"{day:%Y-%m-%dT20:00:00}", "flux": 142.0, "reporting_schedule": "Noon",
             "ninety_day_mean": 131.0}]),
        "/json/predicted_f107cm_flux.json": json.dumps([
            {"date": f"{day:%Y-%m-%d}", "tencmfcst_1_day": 145, "tencmfcst_2_day": 148, "tencmfcst_3_day": 150}]),
        "/text/daily-solar-indices.txt": (
            ":Product: Daily Solar Data\n#  Date  10.7cm Number\n"
            f"{day - timedelta(days=1):%Y %m %d}  139     90      370      1    -999      *\n"
            f"{day:%Y %m %d}  142     96      370      1    -999      *\n"),
        "/json/goes/primary/xrays-6-hour.json": json.dumps([
            row(now - timedelta(hours=2), 4.2e-5), row(now - timedelta(minutes=1), 2.3e-6),
            row(now, 9.9e-9, "0.05-0.4nm")]),
        "/text/drap_global_frequencies.txt": (
            f"# Product Valid At : {now:%Y-%m-%d %H:%M} UTC\n#\n#  X-RAY Message : none\n"
            "      -10  -6\n----------\n 89 |  0.0  1.5\n-89 | 12.4  3.0\n"),
    }


class FakeSwpc(FakeBase):
    def __init__(self, at: float = T0) -> None:
        super().__init__()
        self.docs = documents(at)
        self.broken: set[str] = set()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path in self.broken or request.path not in self.docs:
            return web.Response(status=503)
        return web.Response(text=self.docs[request.path])
