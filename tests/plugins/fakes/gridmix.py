"""Fake providers of the ``gridmix`` source, all on one server, with invented values: Energy-Charts (v2 envelope),
Carbon Intensity, EIA (header key) and Hydro-Québec's records. GET only."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2027, 4, 15, 13, 15, tzinfo=timezone.utc).timestamp()
DAY = NOW // 86400 * 86400
KEY = "eia-fake-key-MARKER"
CC_BY = "CC BY 4.0 (creativecommons.org/licenses/by/4.0), attribution: energy-charts.info"


def solar(t: float) -> float:
    return round(20000 * max(0.0, math.sin((t % 86400 / 3600 - 6) / 14 * math.pi)), 1)


def wind(t: float) -> float:
    return 11000.0 + 1000 * round(math.sin(t / 20000.0), 2)


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def z(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def steps(a: float, b: float, step: int) -> list[float]:
    return [float(t) for t in range(int(a), int(b), step)]


class FakeGridMix(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.status = 200                 # anything else: every answer is that status
        self.body: Any = None             # raw text instead of the answer
        self.license: Any = CC_BY
        self.newest = DAY + 13 * 3600     # the last period that has values
        self.keys_seen: list[str] = []
        self.broken: set[str] = set()     # paths (substrings) that answer 404
        self.dropped: set[str] = set()    # paths (substrings) whose connection is closed

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status != 200:
            return web.Response(status=self.status, headers={"Retry-After": "60"} if self.status == 429 else {})
        path = request.path
        if any(b in request.path_qs for b in self.broken):
            return web.Response(status=404)
        if any(d in request.path_qs for d in self.dropped):
            request.transport.close()              # the connection ends without an answer
            return web.Response()
        if self.body is not None:
            return web.Response(text=self.body)
        if path.startswith("/v2/"):
            return web.json_response(self.energy_charts(path[4:], request.query))
        if path.startswith(("/generation/", "/intensity/", "/regional/")):
            return web.json_response(self.carbon(path))
        return web.json_response(self.quebec())

    # ---- Energy-Charts --------------------------------------------------------------------------------------------

    def envelope(self, series: dict[str, Any], times: list[float], unit: str = "MW") -> dict[str, Any]:
        return {"schema_version": "2.0", "timezone": "UTC", "unit": unit, "license": self.license, "deprecated": False,
                "series": [{"id": k, "name": k.replace("_", " ")} for k in series],
                "data": [{"timestamp": iso(t), "values": {k: f(t) for k, f in series.items()}} for t in times]}

    def energy_charts(self, what: str, query: Any) -> dict[str, Any]:
        newest = self.newest

        def past(f: Any) -> Any:
            return lambda t: f(t) if t <= newest else None

        if what == "public_power":
            series = {
                "hydro_pumped_storage_consumption": past(lambda t: -900.0),
                "cross_border_electricity_trading": past(lambda t: -3000.0),
                "hydro_run_of_river": past(lambda t: 1800.0), "hydro_water_reservoir": past(lambda t: 200.0),
                "biomass": past(lambda t: 4500.0), "fossil_brown_coal_lignite": past(lambda t: 5000.0),
                "fossil_hard_coal": past(lambda t: 2000.0), "fossil_gas": past(lambda t: 6000.0),
                "wind_offshore": past(lambda t: round(wind(t) * 0.2, 1)),
                "wind_onshore": past(lambda t: round(wind(t) * 0.8, 1)), "solar": past(solar),
                # the load comes a little ahead of the generation: that half row is not the mix
                "load": lambda t: 60000.0 if t <= newest + 900 else None,
                "residual_load": past(lambda t: 30000.0), "renewable_share_of_load": past(lambda t: 55.0)}
            return self.envelope(series, steps(DAY - 86400, newest + 1800, 900))
        times = steps(DAY, DAY + 2 * 86400, 900)
        if what == "signal":
            return self.envelope({"share": lambda t: round(40 + solar(t) / 500, 1), "signal": lambda t: 1}, times, "%")
        kind = query.get("production_type")
        f = {"solar": solar, "wind": wind, "load": lambda t: 61000.0}[kind]
        return self.envelope({kind: f}, times)

    # ---- Carbon Intensity -----------------------------------------------------------------------------------------

    @staticmethod
    def mix(t: float) -> list[dict[str, Any]]:
        s = round(solar(t) / 1000, 1)
        parts = {"biomass": 5.0, "coal": 0.0, "imports": 10.0, "gas": round(30 - s / 2, 1), "nuclear": 15.0,
                 "other": 1.0, "hydro": 2.0, "solar": s}
        parts["wind"] = round(100 - sum(parts.values()), 1)
        return [{"fuel": k, "perc": v} for k, v in parts.items()]

    def carbon(self, path: str) -> dict[str, Any]:
        regional = path.startswith("/regional/")
        ahead = "fw48h" in path
        half = NOW // 1800 * 1800
        if ahead and path.split("/")[3] <= z(half):          # as the real service: nothing from the running period
            return {}
        times = steps(half, half + 48 * 3600, 1800) if ahead else \
            steps(DAY - 86400, half + (36 * 3600 if path.startswith("/intensity/") else 1800), 1800)
        rows = []
        for t in times:
            row: dict[str, Any] = {"from": z(t), "to": z(t + 1800)}
            if not path.startswith("/generation/"):
                i = {"forecast": round(200 - solar(t) / 200), "index": "moderate"}
                if not regional:
                    i["actual"] = i["forecast"] + 3 if t <= half else None
                row["intensity"] = i
            if regional or path.startswith("/generation/"):
                row["generationmix"] = self.mix(t)
            rows.append(row)
        if regional:
            return {"data": {"regionid": 3, "shortname": "Example Region", "data": rows}}
        return {"data": rows}

    # ---- Hydro-Québec ---------------------------------------------------------------------------------------------

    def quebec(self) -> dict[str, Any]:
        rows = []
        for t in steps(DAY - 86400 + 1800, DAY + 86400, 3600):
            known = t <= NOW - 5400
            rows.append({"date": iso(t), "valeurs_total": 30000.0 if known else 0.0,
                         "valeurs_hydraulique": 28000.0 if known else None,
                         "valeurs_eolien": 1400.0 if known else None, "valeurs_solaire": 4.0 if known else None,
                         "valeurs_autres": 680.0 if known else None,
                         "valeurs_thermique": 0.0 if t <= NOW - 6 * 3600 else None})
        rows.reverse()
        return {"total_count": len(rows), "results": rows}


class FakeEia(FakeBase):
    """EIA on its own server: its paths start like Energy-Charts'."""

    def __init__(self) -> None:
        super().__init__()
        self.status = 200
        self.body: Any = None
        self.urls: list[str] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.urls.append(str(request.rel_url))
        if request.headers.get("X-Api-Key") != KEY:
            return web.json_response({"error": {"code": "API_KEY_INVALID"}}, status=403)
        if self.status != 200:
            return web.Response(status=self.status)
        if self.body is not None:
            return web.Response(text=self.body)
        rows = []
        newest = DAY + 11 * 3600
        zone = request.query.get("facets[respondent][]")
        for t in sorted(steps(DAY - 86400, newest + 3600 * 3, 3600), reverse=True):
            period = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H")
            if "fuel-type-data" in request.path:
                if t > newest:
                    continue
                for fuel, v in (("WND", 3000), ("SUN", solar(t) / 4), ("NG", 9000), ("NUC", 2200), ("WAT", 2000),
                                ("COL", 2), ("BAT", -500), ("OTH", 900)):
                    rows.append({"period": period, "respondent": zone, "fueltype": fuel, "value": str(round(v))})
            else:
                if t <= newest:
                    rows.append({"period": period, "type": "D", "value": "24000"})
                rows.append({"period": period, "type": "DF", "value": "23000"})
        return web.json_response({"response": {"data": rows}})
