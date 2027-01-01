"""Fakes of the online AIS services, one server per service, each with the few requests the plugin may make. Synthetic
ships only (MMSIs beginning with 199, made-up names) round the observer at latitude 0, longitude 0."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW0 = 1_800_000_000.0
TOKEN = "synthetic-access-token"
KM_PER_DEG = 111.195


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def pos(e_nm: float, n_nm: float) -> tuple[float, float]:
    return round(n_nm * 1.852 / KM_PER_DEG, 6), round(e_nm * 1.852 / KM_PER_DEG, 6)


class Online(FakeBase):
    routes: dict[str, str] = {}

    def __init__(self) -> None:
        super().__init__()
        self.now = NOW0
        self.seen: list[tuple[str, str, dict[str, list[str]], dict[str, str], str]] = []
        self.status: dict[str, int] = {}
        self.headers: dict[str, str] = {}

    def allowed(self, method: str, path: str) -> bool:
        return self.routes.get(path) == method

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.text()
        self.seen.append((request.method, request.path, parse_qs(request.query_string), dict(request.headers), body))
        if request.path in self.status:
            return web.Response(status=self.status[request.path], headers=self.headers, text="no")
        return self.answer(request, body)

    def answer(self, request: web.Request, body: str) -> web.Response:
        raise NotImplementedError

    def paths(self) -> list[str]:
        return [s[1] for s in self.seen]


class FakeDigitraffic(Online):
    routes = {"/locations": "GET", "/vessels": "GET"}

    def location(self, mmsi: int, e: float, n: float, **over: Any) -> dict[str, Any]:
        lat, lon = pos(e, n)
        props = {"mmsi": mmsi, "sog": 12.4, "cog": 88.0, "navStat": 0, "rot": 0, "posAcc": True, "raim": False,
                 "heading": 90, "timestamp": 30, "timestampExternal": int((self.now - 70) * 1000), **over}
        return {"mmsi": mmsi, "type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": props}

    def answer(self, request: web.Request, body: str) -> web.Response:
        if request.path == "/vessels":
            eta = 12 << 16 | 24 << 11 | 6 << 6 | 0
            return web.json_response([
                {"name": "TEST CARGO 1", "timestamp": int(self.now * 1000), "mmsi": 199000001, "callSign": "TST1",
                 "imo": 9999991, "draught": 55, "eta": eta, "posType": 1, "referencePointA": 100,
                 "referencePointB": 30, "referencePointC": 10, "referencePointD": 10, "shipType": 70,
                 "destination": "TESTPORT"},
                {"name": "TEST YACHT 4", "mmsi": 199000004, "callSign": "TSTY4", "imo": 0, "draught": 0,
                 "eta": 0, "referencePointA": 8, "referencePointB": 4, "referencePointC": 2,
                 "referencePointD": 2, "shipType": 37, "destination": ""},
                # nothing of a message 5: 1596 is the broadcast "no ETA" (00-00 24:60)
                {"name": "TEST FERRY 5", "mmsi": 199000005, "imo": 0, "draught": 0, "eta": 1596, "shipType": 60,
                 "destination": "@@@@"}])
        return web.json_response({"type": "FeatureCollection", "dataUpdatedTime": iso(self.now), "features": [
            self.location(199000001, 1.2, 0.4),
            self.location(199000004, 0.8, 0.9, sog=102.3, cog=360, heading=511, navStat=15, timestampExternal=int(
                (self.now - 250) * 1000)),
            self.location(199000005, 2.0, 0.5),
            {"mmsi": 199000009, "type": "Feature", "geometry": None, "properties": {}}]})


class FakeCommunity(Online):
    routes = {"/v1/vessels": "GET"}

    def __init__(self) -> None:
        super().__init__()
        self.rows = [self.row(199000001, "TEST CARGO 1", 1.2, 0.4)]
        self.more = 0
        self.poll: str | None = None

    @staticmethod
    def row(mmsi: int, name: str, e: float, n: float) -> dict[str, Any]:
        lat, lon = pos(e, n)
        return {"mmsi": mmsi, "name": name, "class": "cargo", "ship_type": 70, "transponder_type": "class_a",
                "country": "ZZ", "lat": lat, "lon": lon, "speed_kn": 9.0, "course_deg": 80, "heading_deg": 81,
                "nav_status": "under_way_engine", "length_m": 85, "age_s": 65}

    def answer(self, request: web.Request, body: str) -> web.Response:
        return web.json_response({"data": self.rows, "meta": {"count": len(self.rows), "more": self.more,
                                                              "next": None, "poll": self.poll}})


class FakeBarentsWatch(Online):
    routes = {"/connect/token": "POST", "/latest/combined": "POST"}

    def __init__(self) -> None:
        super().__init__()
        self.tokens = 0

    def answer(self, request: web.Request, body: str) -> web.Response:
        if request.path == "/connect/token":
            self.tokens += 1
            return web.json_response({"access_token": TOKEN, "expires_in": 3600, "token_type": "Bearer"})
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return web.Response(status=401)
        lat, lon = pos(1.2, 0.4)
        return web.json_response([{
            "mmsi": 199000001, "msgtime": iso(self.now - 90), "latitude": lat, "longitude": lon,
            "courseOverGround": 88.0, "speedOverGround": 12.4, "trueHeading": 90, "navigationalStatus": 0,
            "name": "TEST CARGO 1", "callSign": "TST1", "imoNumber": 9999991, "destination": "TESTPORT",
            "eta": "12240600", "draught": 55, "shipLength": 130, "shipWidth": 20, "shipType": 70,
            "dimensionA": 100, "dimensionB": 30, "dimensionC": 10, "dimensionD": 10, "reportClass": "A"},
            {"mmsi": 199000004, "msgtime": iso(self.now - 20), "latitude": lat, "longitude": -lon,
             "speedOverGround": 5.0, "navigationalStatus": 15, "name": "TEST YACHT 4", "shipType": 37,
             "reportClass": "B"}])


class FakeAisHub(Online):
    routes = {"/ws.php": "GET"}

    def __init__(self) -> None:
        super().__init__()
        self.error: str | None = None
        self.plain: str | None = None

    def answer(self, request: web.Request, body: str) -> web.Response:
        if self.plain is not None:
            return web.Response(text=self.plain)
        if self.error is not None:
            return web.Response(text=json.dumps([{"ERROR": True, "ERROR_MESSAGE": self.error}]))
        lat, lon = pos(1.2, 0.4)
        when = datetime.fromtimestamp(self.now - 60, timezone.utc).strftime("%Y-%m-%d %H:%M:%S GMT")
        # served as text, whatever the content type says
        return web.Response(text=json.dumps([{"ERROR": False, "FORMAT": "HUMAN", "RECORDS": 1}, [{
            "MMSI": 199000001, "TIME": when, "LONGITUDE": lon, "LATITUDE": lat, "COG": 88.0, "SOG": 12.4,
            "HEADING": 90, "ROT": 0, "PAC": 1, "NAVSTAT": 0, "IMO": 9999991, "NAME": "TEST CARGO 1",
            "CALLSIGN": "TST1", "TYPE": 70, "A": 100, "B": 30, "C": 10, "D": 10, "DRAUGHT": 5.5,
            "DEST": "TESTPORT", "ETA": "12-24 06:00"}, {
            "MMSI": 199000005, "TIME": when, "LONGITUDE": lon, "LATITUDE": -lat, "COG": 360, "SOG": 102.3,
            "HEADING": 511, "NAVSTAT": 15, "IMO": 0, "NAME": "TEST FERRY 5", "TYPE": 60, "DRAUGHT": 0, "DEST": "",
            "ETA": "00-00 24:60"}]]))
