"""Fake NOAA CO-OPS, CHS IWLS and Open-Meteo Marine servers over one synthetic tide. GET only, invented stations."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc).timestamp()
PERIOD = 12.42 * 3600
HIGH_AT = NOW + 2 * 3600 + 14 * 60      # a high in 2 h 14
MEAN, AMPLITUDE = 1.5, 1.2
NOAA_STATION, CHS_CODE, CHS_ID = "9999999", "99999", "0123456789abcdef01234567"
HOME = "10.1234,20.5678"                # synthetic location secret
API_KEY = "ZZ-SECRET-KEY"
PATHS = ("/api/prod/datagetter", f"/mdapi/prod/webapi/stations/{NOAA_STATION}.json", "/api/v1/stations",
         f"/api/v1/stations/{CHS_ID}/data", "/v1/marine")


class FakeTides(FakeBase):
    def __init__(self, period: float = PERIOD) -> None:
        super().__init__()
        self.period = period
        self.broken = False         # every answer is HTTP 503
        self.garbage = False        # answers are not what the service documents
        self.hilo_only = False      # a NOAA subordinate station

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in PATHS

    def height(self, t: float) -> float:
        return MEAN + AMPLITUDE * math.cos(2 * math.pi * (t - HIGH_AT) / self.period)

    def hilo(self, a: float, b: float) -> list[tuple[float, str, float]]:
        half = self.period / 2
        k = math.ceil((a - HIGH_AT) / half)
        out = []
        while HIGH_AT + k * half <= b:
            t = HIGH_AT + k * half
            out.append((t, "L" if k % 2 else "H", self.height(t)))
            k += 1
        return out

    def samples(self, a: float, b: float, step: int) -> list[float]:
        return [float(t) for t in range(int(math.ceil(a / step)) * step, int(b) + 1, step)]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.broken:
            return web.Response(status=503)
        if self.garbage:
            return web.json_response({"unexpected": True})
        path, q = request.path, request.query
        if path.startswith("/mdapi/"):
            return web.json_response({"stations": [{"id": NOAA_STATION, "name": "Port Example", "lat": 44.0, "lng": -66.0,
                                                    "timezonecorr": -4, "observedst": True}]})
        if path == "/api/prod/datagetter":
            return self._noaa(q)
        if path == "/api/v1/stations":
            return web.json_response([{"id": CHS_ID, "code": CHS_CODE, "officialName": "Exampleton Harbour",
                                       "latitude": 44.5, "longitude": -63.5, "provinceCode": "NS",
                                       "chsRegionCode": "ATL"}])
        if path.endswith("/data"):
            return self._chs(q)
        return self._marine(q)

    def _noaa(self, q) -> web.Response:
        fmt = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")  # noqa: E731
        if q["product"] == "water_level":
            return web.json_response({"data": [{"t": fmt(NOW - 360), "v": "1.234", "q": "p"}]})
        if q["product"] == "water_temperature":
            return web.json_response({"data": [{"t": fmt(NOW - 360), "v": "11.5"}]})
        day = lambda s: datetime.strptime(s, "%Y%m%d").replace(tzinfo=timezone.utc)  # noqa: E731
        a, b = day(q["begin_date"]).timestamp(), (day(q["end_date"]) + timedelta(days=1)).timestamp() - 60
        if q["interval"] == "hilo":
            return web.json_response({"predictions": [{"t": fmt(t), "v": f"{h:.3f}", "type": k}
                                                      for t, k, h in self.hilo(a, b)]})
        if self.hilo_only:
            return web.json_response({"error": {"message": "No Predictions data was found."}})
        return web.json_response({"predictions": [{"t": fmt(t), "v": f"{self.height(t):.3f}"}
                                                  for t in self.samples(a, b, 360)]})

    def _chs(self, q) -> web.Response:
        a, b = (datetime.fromisoformat(q[k].replace("Z", "+00:00")).timestamp() for k in ("from", "to"))
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        code = q["time-series-code"]
        if code == "wlp" and b - a > 7 * 86400:
            return web.Response(status=400)
        if code == "wlp-hilo":
            rows = [(t, h) for t, _k, h in self.hilo(a, b)]
        elif code == "wlp":
            rows = [(t, self.height(t)) for t in self.samples(a, b, 900)]
        else:
            rows = [(NOW - 600, 1.5)]
        return web.json_response([{"eventDate": iso(t), "value": round(h, 3), "qcFlagCode": "1"} for t, h in rows])

    def _marine(self, q) -> web.Response:
        if q.get("apikey") not in (None, API_KEY):
            return web.json_response({"error": True, "reason": "The supplied API key is invalid."}, status=400)
        day = datetime(2026, 6, 15, tzinfo=timezone.utc)
        a = (day - timedelta(days=int(q["past_days"]))).timestamp()
        b = (day + timedelta(days=int(q["forecast_days"]))).timestamp() - 3600
        times = self.samples(a, b, 3600)
        return web.json_response({"timezone": "Etc/GMT", "utc_offset_seconds": 0, "hourly": {
            "time": [int(t) for t in times], "sea_level_height_msl": [round(self.height(t) - MEAN, 3) for t in times]}})
