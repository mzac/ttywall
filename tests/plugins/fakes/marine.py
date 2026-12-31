"""Fake Open-Meteo Marine, NDBC realtime files and NWS alerts. GET only, synthetic sea, invented buoy 99999."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2026, 6, 15, 12, 20, tzinfo=timezone.utc).timestamp()
HOME = "10.1234,20.5678"                # synthetic location secret
API_KEY = "ZZ-SECRET-KEY"
BUOY = "99999"
TXT_HEAD = ("#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE\n"
            "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft\n")
SPEC_HEAD = ("#YY  MM DD hh mm WVHT  SwH  SwP  WWH  WWP SwD WWD  STEEPNESS  APD MWD\n"
             "#yr  mo dy hr mn    m    m  sec    m  sec  -  degT     -      sec degT\n")


def stamp(minutes_ago: int) -> str:
    return (datetime.fromtimestamp(NOW, timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y %m %d %H %M")


def txt(wvht: str = "2.4", wtmp: str = "14.5", age: int = 20) -> str:
    """Newest first; the newest line has wind only, as real buoys report waves less often."""
    return (TXT_HEAD
            + f"{stamp(age)} 260  6.0  8.0    MM    MM    MM  MM 1012.0    MM    MM    MM   MM   MM    MM\n"
            + f"{stamp(age + 10)} 250  7.0  9.0   {wvht}    14   8.0 280 1012.0    MM  {wtmp}    MM   MM   MM    MM\n")


def spec(age: int = 30) -> str:
    return SPEC_HEAD + f"{stamp(age)}  2.4  2.1 13.8  0.9  5.0   W WSW      SWELL  8.0 280\n"


def alert(n: int, event: str, severity: str = "Moderate") -> dict:
    return {"id": f"urn:example:{n}", "properties": {
        "id": f"urn:example:{n}", "event": event, "severity": severity, "status": "Actual",
        "headline": f"{event} for Example Bay", "effective": "2026-06-15T10:00:00+00:00"}}


class FakeMarine(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.broken: set[str] = set()      # "marine", "ndbc", "nws": answer HTTP 503
        self.garbage: set[str] = set()     # answer something else than documented
        self.inland = False                # every value null
        self.refuse_inland = False         # HTTP 400 "No data is available"
        self.files: dict[str, str] = {"txt": txt(), "spec": spec()}
        self.alerts: list[dict] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and (path in ("/v1/marine", "/alerts/active")
                                    or path in (f"/data/realtime2/{BUOY}.txt", f"/data/realtime2/{BUOY}.spec"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path, q = request.path, request.query
        kind = "marine" if path == "/v1/marine" else "nws" if path == "/alerts/active" else "ndbc"
        if kind in self.broken:
            return web.Response(status=503)
        if kind in self.garbage:
            return web.Response(text="<html>no</html>") if kind == "ndbc" else web.json_response({"unexpected": True})
        if kind == "nws":
            return web.json_response({"features": self.alerts})
        if kind == "ndbc":
            text = self.files.get(path.rsplit(".", 1)[1])
            return web.Response(status=404) if text is None else web.Response(text=text)
        return self._marine(q)

    def _marine(self, q) -> web.Response:
        if q.get("apikey") not in (None, API_KEY):
            return web.json_response({"error": True, "reason": "The supplied API key is invalid."}, status=400)
        if self.refuse_inland:
            return web.json_response({"error": True, "reason": "No data is available for this location"}, status=400)
        day = datetime(2026, 6, 15, tzinfo=timezone.utc)
        days = int(q["forecast_days"])
        times = [int((day + timedelta(hours=h)).timestamp()) for h in range(days * 24)]

        def value(name: str, h: int) -> float | None:
            if self.inland:
                return None
            if "direction" in name:
                return 285.0 if not name.startswith("wind") else 200.0
            if "period" in name:
                return 7.0 if name.startswith("wind") else 13.0 if "swell" in name else 9.0
            if name == "sea_surface_temperature":
                return round(14.0 + (h % 24) / 24, 1)
            base = 0.5 if name.startswith("secondary") or name.startswith("wind") else 1.6
            return round(base + 0.6 * math.sin(h / 12.0), 2)

        hourly = {n: [value(n, h) for h in range(days * 24)] for n in q["hourly"].split(",")}
        daily = {n: [None if self.inland else 285.0 if "direction" in n else 11.0 if "period" in n
                     else round(1.8 + 0.2 * (d % 4), 1) for d in range(days)] for n in q["daily"].split(",")}
        return web.json_response({"timezone": "Etc/GMT", "utc_offset_seconds": 0,
                                  "hourly": {"time": times, **hourly},
                                  "daily": {"time": [times[d * 24] for d in range(days)], **daily}})
