"""A fake AIS-catcher read API (``/api/v1``), after the layout of v0.71 and later. Synthetic vessels only: MMSIs begin
with 199 (no country has those digits), made-up names, the observer at latitude 0, longitude 0. Only GET of the
documented paths the plugin may use is allowed."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW0 = 1_800_000_000.0
KEY = "synthetic-ais-key"
ALLOWED = ("/api/v1", "/api/v1/vessels", "/api/v1/events", "/api/v1/statistics", "/api/v1/health")
KM_PER_DEG = 111.195


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def vessel(mmsi: int, name: str | None, e_nm: float | None, n_nm: float | None, **over: Any) -> dict[str, Any]:
    """One vessel as the API gives it, ``e_nm``/``n_nm`` nautical miles east and north of the station."""
    v: dict[str, Any] = {
        "mmsi": mmsi, "name": name, "callsign": None, "imo": None, "destination": None, "class": "cargo",
        "ship_type": 70, "transponder_type": "class_a", "country": "ZZ", "lat": None, "lon": None,
        "distance_nm": None, "bearing_deg": None, "speed_kn": 0.0, "course_deg": None, "heading_deg": None,
        "nav_status": "under_way_engine", "to_bow_m": 100, "to_stern_m": 30, "to_port_m": 10, "to_starboard_m": 10,
        "eta": None, "age_s": 5}
    if e_nm is not None and n_nm is not None:
        v["lat"], v["lon"] = n_nm * 1.852 / KM_PER_DEG, e_nm * 1.852 / KM_PER_DEG
        v["distance_nm"] = math.hypot(e_nm, n_nm)
        v["bearing_deg"] = math.degrees(math.atan2(e_nm, n_nm)) % 360
    v.update(over)
    return v


def default_vessels() -> list[dict[str, Any]]:
    return [
        vessel(199000001, "TEST CARGO 1", 1.2, 0.4, speed_kn=12.4, course_deg=88.0, heading_deg=90, callsign="TST1",
               imo=9999991, destination="TESTPORT", eta={"month": 12, "day": 24, "hour": 6, "minute": 0}),
        vessel(199000002, "TEST TANKER 2", -3.0, 2.0, **{"class": "tanker"}, ship_type=80,
               nav_status="at_anchor", speed_kn=0.1, to_bow_m=150, to_stern_m=33),
        vessel(199000003, "TEST FERRY 3", 0.3, -0.5, **{"class": "passenger"}, ship_type=60,
               nav_status="moored", speed_kn=0.0, destination="NORTH PIER"),
        vessel(199000004, "TEST YACHT 4", 0.8, 0.9, **{"class": "class_b"}, ship_type=37, transponder_type="class_b",
               speed_kn=5.5, course_deg=200.0, callsign="TSTY4", nav_status=None, to_bow_m=8, to_stern_m=4),
        vessel(199000005, "TEST SAIL 5", -0.6, -0.2, **{"class": "special"}, ship_type=36,
               nav_status="under_way_sailing", speed_kn=4.0, course_deg=10.0, to_bow_m=9, to_stern_m=3),
        vessel(199000006, "TEST FISHER 6", 4.0, -4.0, **{"class": "fishing"}, ship_type=30, nav_status="fishing",
               speed_kn=2.5, to_bow_m=8, to_stern_m=4),
        vessel(199000007, "TEST BUOY", 0.1, 0.1, **{"class": "aton"}, ship_type=None, transponder_type="aton",
               nav_status=None, speed_kn=None),
        vessel(199000008, "TEST SHORE", 0.0, 0.2, **{"class": "base_station"}, ship_type=None,
               transponder_type="base_station", nav_status=None, speed_kn=None),
    ]


class FakeAis(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.now = NOW0
        self.vessels = {v["mmsi"]: v for v in default_vessels()}
        self.changed: set[int] = set()
        self.page_size: int | None = None  # smaller than the asked limit, to force paging
        self.key: str | None = None
        self.health = "ok"
        self.messages = 240
        self.events: list[dict[str, Any]] = []
        self.expire_s = 1800
        self.status: dict[str, int] = {}  # path -> forced status
        self.retry_after = "30"
        self.gone_once = False
        self.next_override: str | None = None
        self.full_next = False
        self.auth_seen: list[str] = []
        self.raw: bytes | None = None

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and path in ALLOWED

    def update(self, mmsi: int, **over: Any) -> None:
        self.vessels[mmsi].update(over)
        self.changed.add(mmsi)

    def add(self, v: dict[str, Any]) -> None:
        self.vessels[v["mmsi"]] = v
        self.changed.add(v["mmsi"])

    def problem(self, status: int) -> web.Response:
        headers = {"Retry-After": self.retry_after} if status == 429 else {}
        return web.json_response({"status": status}, status=status, headers=headers)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.auth_seen.append(request.headers.get("Authorization", ""))
        if self.key and request.headers.get("Authorization") != f"Bearer {self.key}":
            return self.problem(401)
        if path in self.status:
            return self.problem(self.status[path])
        if self.raw is not None:
            return web.Response(body=self.raw, content_type="application/json")
        q = request.query
        if path == "/api/v1/vessels":
            return self._vessels(q)
        if path == "/api/v1/events":
            data = self.events
            if q.get("cursor"):
                data = self.events[int(q["cursor"].split("_")[1]):]
            poll = f"/api/v1/events?cursor=evt_{len(self.events)}&limit=100"
            return web.json_response({"data": data, "meta": {"count": len(data), "next": None, "poll": poll}})
        if path == "/api/v1/health":
            body: dict[str, Any] = {"version": 1, "time": iso(self.now), "ais": self.health}
            if q.get("view") != "brief":
                body["stations"] = {"0": {"ais": {"status": self.health}}}
            return web.json_response(body, status=503 if self.health == "down" else 200)
        if path == "/api/v1/statistics":
            return web.json_response({"messages_per_second": self.messages / 60,
                                      "last_minute": {"messages": self.messages}})
        return self.problem(404)

    def _vessels(self, q: Any) -> web.Response:
        cursor = q.get("cursor", "")
        if cursor and self.gone_once:
            self.gone_once = False
            return self.problem(410)
        offset, poll_only = 0, cursor.startswith("v_1_")
        if cursor.startswith("p_"):
            _, offset_s, kind = cursor.split("_")
            offset, poll_only = int(offset_s), kind == "c"
        full = not poll_only or self.full_next
        rows = [v for m, v in self.vessels.items() if full or m in self.changed]
        limit = min(int(q.get("limit", "100")), self.page_size or 10_000)
        page, rest = rows[offset:offset + limit], rows[offset + limit:]
        nxt = None
        if rest:
            nxt = "/api/v1/vessels?" + urlencode({"cursor": f"p_{offset + limit}_{'a' if full else 'c'}", "limit": limit})
        meta = {"count": len(page), "next": self.next_override or nxt, "more": len(rest),
                "poll": "/api/v1/vessels?cursor=v_1_1", "full": full and not offset, "expire_s": self.expire_s}
        if offset + limit >= len(rows):
            self.changed.clear()
        return web.json_response({"data": page, "meta": meta})
