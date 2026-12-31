"""A fake Tempest cloud: REST (/swd/rest/...) and WebSocket (/swd/data), synthetic ids and a synthetic token.
Records every request and every WebSocket message the plugin sends; ``violations`` is anything outside the five
allowed GET paths or any WebSocket message that is not a ``listen_*``."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from aiohttp import WSMsgType, web

from tests.plugins.fakes.base import FakeBase

TOKEN = "LEAKMARK-0000-tok-9f3a7c"          # a marker that must never reach a log, error, fact or item
STATION_ID, DEVICE_ID, HUB_ID = 4242, 7001, 7000
ST, HB = "ST-00000001", "HB-00000001"
ALLOWED = [r"^/swd/rest/stations$", r"^/swd/rest/stations/\d+$", r"^/swd/rest/observations/station/\d+$",
           r"^/swd/rest/observations/device/\d+$", r"^/swd/rest/better_forecast$"]


def stations(n: int = 1, position: tuple[float, float] | None = None, tz: str = "UTC") -> dict[str, Any]:
    out = []
    for i in range(n):
        out.append({"station_id": STATION_ID + i, "name": f"Test Station {i + 1}", "timezone": tz,
                    **({"latitude": position[0], "longitude": position[1]} if position else {}),
                    "devices": [{"device_id": HUB_ID + 10 * i, "serial_number": f"HB-0000000{i + 1}", "device_type": "HB"},
                                {"device_id": DEVICE_ID + 10 * i, "serial_number": f"ST-0000000{i + 1}", "device_type": "ST"}]})
    return {"status": {"status_code": 0, "status_message": "SUCCESS"}, "stations": out}


def row(ts: int, temp: float = 20.0, rain: float = 0.0) -> list[Any]:
    # ts, lull, avg, gust, dir, sample, pressure, temp, rh, lux, uv, solar, rain, ptype, dist, strikes, battery, interval, +4 API fields
    return [ts, 1.0, 3.0, 5.0, 270, 3, 1000.0, temp, 50.0, 30000, 4.2, 300, rain, 0, 0, 0, 2.6, 1, rain, 0, 0, 0]


def forecast(t0: int = 1_800_000_000, hours: int = 60, days: int = 10) -> dict[str, Any]:
    icons = ["clear-day", "partly-cloudy-day", "cloudy", "possibly-rainy-day", "rainy", "thunderstorm", "snow", "foggy", "windy"]
    return {"status": {"status_code": 0, "status_message": "SUCCESS"}, "timezone": "UTC", "timezone_offset_minutes": 60,
            "current_conditions": {"conditions": "Partly Cloudy", "icon": "partly-cloudy-day", "air_temperature": 20.0},
            "forecast": {"hourly": [{"time": t0 + 3600 * n, "air_temperature": 10 + n % 8, "precip_probability": (n * 5) % 100,
                                     "icon": icons[n % len(icons)], "conditions": "x"} for n in range(hours)],
                         "daily": [{"day_start_local": t0 - t0 % 86400 + 86400 * n - 3600, "air_temp_high": 20 - n, "air_temp_low": 10 - n,
                                    "precip_probability": 10 * n, "icon": icons[n % len(icons)]} for n in range(days)]}}


class FakeTempestCloud(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.token = TOKEN
        self.n_stations = 1
        self.history: list[list[Any]] = []         # what /observations/device answers (filtered by time_start/time_end)
        self.status_code = 0                       # status.status_code inside a 200 answer
        self.fail: dict[str, int] = {}             # path suffix -> HTTP status to answer
        self.forecast_body = forecast()
        self.ws_script: list[dict[str, Any]] = []  # messages sent after listen_start
        self.ws_received: list[dict[str, Any]] = []
        self.ws_connects = 0
        self.ws_drop_after_script = False
        self.ws_queries: list[str] = []
        self.gate: Any = None                        # an asyncio.Event: /stations answers only once it is set

    def allowed(self, method: str, path: str) -> bool:
        if path == "/swd/data":
            return True
        return method == "GET" and any(re.match(p, path) for p in ALLOWED)

    def query_log(self, suffix: str) -> list[str]:
        return [q for _, q in self.requests if q.split("?")[0].endswith(suffix)]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path == "/swd/data":
            return await self.ws(request)
        if request.query.get("token") != self.token:
            return web.json_response({"status": {"status_code": 401, "status_message": "Unauthorized"}}, status=401)
        for suffix, status in self.fail.items():
            if request.path.endswith(suffix):
                return web.json_response({"status": {"status_code": status}}, status=status)
        status = {"status_code": self.status_code, "status_message": "SUCCESS" if not self.status_code else "DATA_ERROR - null"}
        if request.path == "/swd/rest/stations":
            if self.gate is not None:
                await self.gate.wait()
            return web.json_response({**stations(self.n_stations, getattr(self, 'position', None), getattr(self, 'tz', 'UTC')), "status": status})
        if request.path.startswith("/swd/rest/observations/device/"):
            t0, t1 = int(request.query.get("time_start", 0)), int(request.query.get("time_end", 1 << 40))
            obs = [r for r in self.history if t0 <= r[0] <= t1]
            return web.json_response({"status": status, "device_id": DEVICE_ID, "type": "obs_st", "obs": obs or None})
        if request.path == "/swd/rest/better_forecast":
            return web.json_response({**self.forecast_body, "status": status})
        return web.json_response({"status": status})

    async def ws(self, request: web.Request) -> web.StreamResponse:
        self.ws_queries.append(request.query_string)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if request.query.get("token") != self.token:
            await ws.close()
            return ws
        self.ws_connects += 1
        started = False
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            import json
            doc = json.loads(msg.data)
            self.ws_received.append(doc)
            if doc.get("type") not in ("listen_start", "listen_stop", "listen_rapid_start", "listen_rapid_stop"):
                self.violations.append(("WS", doc.get("type")))
            await ws.send_json({"type": "ack", "id": doc.get("id")})
            if doc.get("type") == "listen_rapid_start" and not started:
                started = True
                for m in self.ws_script:
                    await ws.send_json(m)
                if self.ws_drop_after_script:
                    await ws.close()
                    break
        return ws
