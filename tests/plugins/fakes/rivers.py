"""Fake providers of the ``rivers`` source, all on one server, with invented gauges: the Environment Agency,
PEGELONLINE, MSC GeoMet and the USGS Water Data API. GET only."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = datetime(2027, 4, 20, 9, 30, tzinfo=timezone.utc).timestamp()


def level(t: float) -> float:
    """Metres at time ``t``: a slow fall, then a rise over the last hours."""
    h = (t - NOW) / 3600
    return round(1.20 + 0.30 * math.exp(-(h + 120) / 60) + 0.70 / (1 + math.exp(-(h + 5) / 4.0)), 3)


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class FakeRivers(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.now = NOW
        self.newest = NOW - 900           # the time of the last reading
        self.status = 200
        self.body: Any = None             # raw text instead of the answer
        self.broken: set[str] = set()     # parts of a path that answer 404
        self.mashed = False               # well formed JSON of the wrong shape
        self.empty = False                # no readings in the window
        self.key = ""                     # the only USGS key that is accepted; requests without one pass
        self.sent_keys: list[str] = []
        self.second_sensor = ""           # another USGS level series: "before" or "after" the first, or "only"
        self.page = 10_000                # rows of a USGS "continuous" page

    def times(self, since: float) -> list[float]:
        start = since - since % 900
        return [float(t) for t in range(int(start), int(self.newest) + 1, 900) if t >= since] if not self.empty else []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = unquote(request.path)
        if self.status != 200:
            return web.Response(status=self.status, headers={"Retry-After": "60"} if self.status == 429 else {})
        if any(b in path for b in self.broken):
            return web.Response(status=404, text="<html>not found</html>")
        if self.body is not None:
            return web.Response(text=self.body)
        if self.mashed:
            return web.json_response({"items": [1, 2], "features": "x", "timeseries": None})
        q = request.query
        if path.startswith("/collections/") and "continuous" in path or path.endswith("monitoring-locations/items"):
            key = request.headers.get("X-Api-Key", "")
            self.sent_keys.append(key)
            if key and key != self.key:
                return web.json_response({"error": {"code": "API_KEY_INVALID"}}, status=403)
            return web.json_response(self.usgs(path, q))
        if path.startswith("/id/"):
            return web.json_response({"meta": {}, "items": self.ea(path, q)})
        if path.startswith("/collections/"):
            return web.json_response({"type": "FeatureCollection", "features": self.wsc(path, q)})
        return web.json_response(self.pegel(path, q))

    # ---- Environment Agency ---------------------------------------------------------------------------------------

    def ea(self, path: str, q: Any) -> Any:
        parts = path.strip("/").split("/")
        if parts == ["id", "stations"]:
            return [{"stationReference": "0000TH", "label": "Greyholm Bridge", "riverName": "Saltmarsh River"}]
        if parts[1] == "stations":
            sid = parts[2]
            name = {"0000TH": "Greyholm Bridge", "0001TH": "Upper Weir"}.get(sid, "Mill Lane")
            base = {"notation": f"{sid}-level-stage-i-15_min-mASD", "parameter": "level", "qualifier": "Stage",
                    "unitName": "mASD", "valueType": "instantaneous",
                    "latestReading": {"dateTime": iso(self.newest), "value": level(self.newest)}}
            datum = {**base, "notation": f"{sid}-level-stage-i-15_min-mAOD", "unitName": "mAOD",
                     "latestReading": "http://example.com/old"}
            flow = {"notation": f"{sid}-flow--i-15_min-m3_s", "parameter": "flow", "qualifier": "", "unitName": "m3/s",
                    "valueType": "instantaneous"}
            return {"label": name, "riverName": "Saltmarsh River", "measures": [datum, base, flow],
                    "stageScale": {"typicalRangeLow": 0.9, "typicalRangeHigh": 2.1, "scaleMax": 4,
                                   "maxOnRecord": {"value": 3.62, "dateTime": "2019-11-08T04:00:00"}}}
        since = epoch(q["since"])
        flow = "-flow-" in parts[2]
        return [{"dateTime": iso(t), "value": round(11.5 * max(0.0, level(t) - 0.25) ** 1.9, 2) if flow else level(t)}
                for t in reversed(self.times(since))]

    # ---- PEGELONLINE (centimetres) --------------------------------------------------------------------------------

    def pegel(self, path: str, q: Any) -> Any:
        if path == "/stations.json":
            if q.get("waters") == "SALZBACH" or q.get("fuzzyId", "").lower() == "neustädt":
                return [{"shortname": "NEUSTÄDT", "longname": "NEUSTÄDT", "water": {"longname": "SALZBACH"}}]
            return []
        parts = path.strip("/").split("/")
        if len(parts) == 2:
            cm = lambda code, v, **kw: {"shortname": code, "unit": "cm", "value": v, **kw}   # noqa: E731
            return {"longname": "NEUSTÄDT", "water": {"longname": "SALZBACH"}, "timeseries": [
                {"shortname": "W", "unit": "cm",
                 "currentMeasurement": {"timestamp": iso(self.newest), "value": round(level(self.newest) * 100)},
                 "characteristicValues": [cm("M_I", 620.0), cm("M_II", 730.0), cm("MW", 297.0),
                                          cm("HHW", 1069.0, occurrences=["1926-01-01"])]},
                {"shortname": "Q", "unit": "m³/s"}]}
        flow = parts[2] == "Q"
        return [{"timestamp": iso(t), "value": 26.0 if flow else round(level(t) * 100)}
                for t in self.times(epoch(q["start"]))]

    # ---- Water Survey of Canada -----------------------------------------------------------------------------------

    def wsc(self, path: str, q: Any) -> list[dict[str, Any]]:
        if path.endswith("hydrometric-stations/items"):
            if q.get("STATION_NUMBER", "00AA001") != "00AA001":
                return []
            return [{"properties": {"STATION_NUMBER": "00AA001", "REAL_TIME": 1,
                                    "STATION_NAME": "SALTMARSH RIVER AT GREYHOLM"}}]
        since = epoch(q["datetime"].split("/")[0])
        return [{"properties": {"DATETIME": iso(t), "LEVEL": round(57.0 + level(t), 3), "DISCHARGE": 1470.0}}
                for t in reversed(self.times(since))]

    # ---- U.S. Geological Survey (feet and cubic feet per second, values as text) ----------------------------------

    def usgs_rows(self, loc: str, codes: list[str], times: list[float]) -> list[dict[str, Any]]:
        rows = []
        for t in times:
            for code in codes:
                flow = code == "00060"
                rows.append({"monitoring_location_id": loc, "parameter_code": code, "time": iso(t),
                             "time_series_id": "ts-flow" if flow else "ts-level",
                             "value": "1000" if flow else f"{level(t) / 0.3048:.4f}",
                             "unit_of_measure": "ft^3/s" if flow else "ft", "approval_status": "Provisional"})
        if self.second_sensor and "00065" in codes:
            other = [{**r, "time_series_id": "ts-level-2", "value": "328"} for r in rows if r["unit_of_measure"] == "ft"]
            rows = other + rows if self.second_sensor == "before" else rows + other
            if self.second_sensor == "only":
                rows = [r for r in rows if r["time_series_id"] != "ts-level"]
        return rows

    def usgs(self, path: str, q: Any) -> dict[str, Any]:
        collection = path.split("/")[2]
        features = lambda rows, ids=None: [{"type": "Feature", "id": i, "properties": r, "geometry": None}  # noqa: E731
                                           for i, r in zip(ids or (str(n) for n in range(len(rows))), rows)]
        links: list[dict[str, str]] = []
        if collection == "monitoring-locations":
            known = {"USGS-00000001": "SALTMARSH RIVER NEAR GREYHOLM, XX",
                     "USGS-00000002": "SALTMARSH RIVER BL UPPER WEIR, XX"}
            if "id" in q:
                known = {k: v for k, v in known.items() if k == q["id"]}
            elif "SALTMARSH" not in q["filter"].upper():
                known = {}
            return {"type": "FeatureCollection", "links": links,
                    "features": features([{"monitoring_location_name": v} for v in known.values()], list(known))}
        loc = q["monitoring_location_id"]
        codes = q["parameter_code"].split(",")
        if collection == "latest-continuous":
            rows = [r for i in loc.split(",") for r in self.usgs_rows(i, codes, [self.newest - self.newest % 900])]
            old = {**rows[-1], "time": "2001-01-01T00:00:00+00:00", "time_series_id": "ts-old", "value": "99"}
            return {"type": "FeatureCollection", "links": links, "features": features(rows + [old])}
        rows = self.usgs_rows(loc, codes, self.times(epoch(q["datetime"].split("/")[0])))
        rows.append({**rows[-1], "time_series_id": "ts-level", "value": "-999999", "time": iso(self.newest + 60)}
                    if rows else {})
        start = int(q.get("cursor", 0))
        if start + self.page < len(rows):
            links.append({"rel": "next", "href": f"https://example.com/next?cursor={start + self.page}"})
        return {"type": "FeatureCollection", "links": links, "features": features(rows[start:start + self.page])}
