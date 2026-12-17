"""A fake ADS-B decoder (readsb / tar1090 style ``data/aircraft.json``) with moving synthetic traffic around 0/0.

Everything is made up: hex codes ``a0xxxx``, callsigns ``TST...``, a receiver at latitude 0, longitude 0 (the tests
that need to see a coordinate leak move it to a recognisable fake value). Only GET is allowed.
"""

from __future__ import annotations

import json
import math
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

EARTH_KM = 6371.0088
NOW0 = 1_800_000_000.0


def destination(lat0: float, lon0: float, dist_km: float, bearing: float) -> tuple[float, float]:
    """The point ``dist_km`` from (lat0, lon0) on ``bearing`` degrees (great circle)."""
    p1, l1, b, d = math.radians(lat0), math.radians(lon0), math.radians(bearing), dist_km / EARTH_KM
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), math.degrees(l2)


class Plane:
    """One synthetic aircraft that flies a straight line (east/north km from the receiver, ground speed kt)."""

    def __init__(self, hex: str, flight: str, e: float, n: float, track: float, gs: float, alt: Any = 35000,
                 vs: float = 0, squawk: str = "1200", t: str = "B738", reg: str = "N123TS", **extra: Any) -> None:
        self.hex, self.flight, self.e, self.n, self.track, self.gs = hex, flight, e, n, track, gs
        self.alt, self.vs, self.squawk, self.t, self.reg, self.extra = alt, vs, squawk, t, reg, extra

    def step(self, dt: float) -> None:
        km = self.gs * 1.852 * dt / 3600
        self.e += km * math.sin(math.radians(self.track))
        self.n += km * math.cos(math.radians(self.track))


def default_traffic() -> list[Plane]:
    return [
        Plane("a00001", "TST101", 20, 30, 225, 450, 36000, 0, "1200", "A320", "N101TS"),
        Plane("a00002", "TST202", -45, 10, 90, 380, 22000, 1800, "4521", "B738", "N202TS"),
        Plane("a00003", "TST303", 5, -12, 10, 240, 8200, -900, "2001", "E75L", "N303TS"),
        Plane("a00004", "TST404", 60, 55, 270, 500, 39000, 0, "3301", "B77W", "N404TS"),
        Plane("a00005", "TST505", -30, -70, 45, 420, 31000, 0, "1000", "A333", "N505TS"),
        Plane("a00006", "TST606", 110, -40, 300, 480, 37000, 0, "6100", "B789", "N606TS"),
        Plane("a00007", "TST707", 2, 4, 180, 90, "ground", 0, "7000", "C172", "N707TS"),
        Plane("a00008", "TST808", -8, 22, 135, 140, 3500, 0, "7000", "C172", "N808TS"),
    ]


class FakeAdsb(FakeBase):
    def __init__(self, prefix: str = "", lat: float = 0.0, lon: float = 0.0) -> None:
        super().__init__()
        self.prefix = prefix
        self.lat, self.lon = lat, lon
        self.now = NOW0
        self.messages = 1_000_000
        self.msg_rate = 150.0  # messages per second of decoder time
        self.planes = default_traffic()
        self.serve_receiver = True  # receiver.json carries lat/lon
        self.receiver_pos = True
        self.r_dst = False  # add r_dst / r_dir (nm, degrees) to every aircraft
        self.raw: str | None = None  # a body to answer for aircraft.json instead
        self.status_override: int | None = None
        self.fr24: dict[str, Any] | None = {"feed_status": "connected", "rx_connected": "1", "d11_map_size": "7"}
        self.stats: dict[str, Any] = {"last1min": {"local": {"peak_signal": -3.5}}}
        self.freeze = False

    def advance(self, dt: float = 2.0) -> None:
        """Let ``dt`` seconds of decoder time pass: planes fly, the message counter grows."""
        if self.freeze:
            return
        self.now += dt
        self.messages += int(self.msg_rate * dt)
        for p in self.planes:
            p.step(dt)

    def aircraft_doc(self) -> dict[str, Any]:
        out = []
        for p in self.planes:
            d, b = math.hypot(p.e, p.n), math.degrees(math.atan2(p.e, p.n)) % 360
            lat, lon = destination(self.lat, self.lon, d, b)
            a: dict[str, Any] = {"hex": p.hex, "flight": p.flight.ljust(8), "alt_baro": p.alt, "gs": p.gs,
                                 "track": p.track, "baro_rate": p.vs, "squawk": p.squawk, "lat": lat, "lon": lon,
                                 "seen": 0.4, "seen_pos": 0.4, "rssi": -12.5, "messages": 123, "t": p.t, "r": p.reg,
                                 "category": "A3"}
            if self.r_dst:
                a["r_dst"], a["r_dir"] = round(d / 1.852, 1), round(b, 1)
            a.update(p.extra)
            out.append(a)
        return {"now": self.now, "messages": self.messages, "aircraft": out}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.status_override:
            return web.Response(status=self.status_override)
        path = request.path
        if path == "/monitor.json":
            return web.json_response(self.fr24) if self.fr24 is not None else web.Response(status=404)
        pre = self.prefix + "/data/"
        if path == pre + "aircraft.json":
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.Response(text=json.dumps(self.aircraft_doc()), content_type="application/json")
        if path == pre + "receiver.json":
            if not self.serve_receiver:
                return web.Response(status=404)
            doc: dict[str, Any] = {"version": "synthetic", "refresh": 1000, "history": 120}
            if self.receiver_pos:
                doc.update(lat=self.lat, lon=self.lon)
            return web.json_response(doc)
        if path == pre + "stats.json":
            return web.json_response(self.stats)
        return web.Response(status=404, text="not found")
