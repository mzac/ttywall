"""A fake GTFS-realtime agency (synthetic stops, routes and trips): protobuf feeds and a static zip. Only GET is allowed."""

from __future__ import annotations

import io
import zipfile

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f(num: int, value) -> bytes:
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, int):
        return varint(num << 3) + varint(value)
    return varint(num << 3 | 2) + varint(len(value)) + value


def event(delay=None, time=None) -> bytes:
    return (f(1, delay) if delay is not None else b"") + (f(2, time) if time is not None else b"")


def stop_update(stop, time=None, delay=None, rel=0) -> bytes:
    out = f(4, stop)
    if time is not None or delay is not None:
        out += f(3, event(delay, time))
    if rel:
        out += f(5, rel)
    return out


def trip_update(trip, route, stops=(), rel=0) -> bytes:
    desc = f(1, trip) + (f(4, rel) if rel else b"") + (f(5, route) if route else b"")
    return f(1, desc) + b"".join(f(2, s) for s in stops)


def entity(eid, trip_update_bytes=None, alert_bytes=None) -> bytes:
    return f(1, eid) + (f(3, trip_update_bytes) if trip_update_bytes is not None else b"") + \
        (f(5, alert_bytes) if alert_bytes is not None else b"")


def alert(header, description="", routes=(), stops=(), effect=0, severity=0, period=None, agency=False) -> bytes:
    def tr(t):
        return f(1, f(1, t))
    out = b""
    if period:
        out += f(1, f(1, period[0]) + (f(2, period[1]) if period[1] else b""))
    for r in routes:
        out += f(5, f(2, r))
    for s in stops:
        out += f(5, f(5, s))
    if agency:
        out += f(5, f(1, "agency1"))
    if effect:
        out += f(7, effect)
    out += f(10, tr(header))
    if description:
        out += f(11, tr(description))
    if severity:
        out += f(14, severity)
    return out


def feed(timestamp, entities) -> bytes:
    return f(1, f(1, "2.0") + f(3, timestamp)) + b"".join(f(2, e) for e in entities)


STATIC_FILES = {
    "routes.txt": "route_id,route_short_name,route_long_name\nR1,10,Example Line\nR2,22,Sample Express\n",
    "stops.txt": "stop_id,stop_name\nS1,Main Street\nS2,Library\n",
    "trips.txt": "route_id,service_id,trip_id,trip_headsign\nR1,wk,T1,Harbour\nR1,wk,T2,Airport\nR2,wk,T3,Central\n",
}


def static_zip(files=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in (files or STATIC_FILES).items():
            z.writestr(k, v)
    return buf.getvalue()


class FakeTransit(FakeBase):
    """/trips and /alerts serve ``self.trips`` / ``self.alerts`` (bytes), /static the zip. ``key`` set: the header
    ``x-api-key`` must match."""

    def __init__(self) -> None:
        super().__init__()
        self.trips = b""
        self.alerts = b""
        self.static = static_zip()
        self.key: str | None = None
        self.status_override: int | None = None
        self.headers_seen: list[dict[str, str]] = []

    def count(self, path: str) -> int:
        return sum(1 for _, p in self.requests if p == path)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.headers_seen.append(dict(request.headers))
        if self.key is not None and request.headers.get("x-api-key") != self.key:
            return web.Response(status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path == "/moved":
            raise web.HTTPFound("/static")
        body = {"/trips": self.trips, "/alerts": self.alerts, "/static": self.static}.get(request.path)
        if body is None:
            return web.Response(status=404)
        return web.Response(body=body, content_type="application/octet-stream")
