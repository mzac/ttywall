"""Fake ASCOM Alpaca server and fake PHD2 event server (synthetic data only). Both fail the test on a write: the
Alpaca fake on anything but GET, the PHD2 fake on any byte it receives (``violations``, checked at teardown)."""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

SITE_MEMBERS = ("sitelatitude", "sitelongitude", "siteelevation", "siderealtime")


def pointing(hour_angle_h: float, dec: float, lat: float = 40.0) -> tuple[float, float]:
    """(altitude, azimuth from north through east) for an invented site at latitude 40."""
    h, d, p = math.radians(hour_angle_h * 15), math.radians(dec), math.radians(lat)
    alt = math.asin(math.sin(p) * math.sin(d) + math.cos(p) * math.cos(d) * math.cos(h))
    az = math.atan2(-math.cos(d) * math.sin(h), math.sin(d) * math.cos(p) - math.cos(d) * math.cos(h) * math.sin(p))
    return math.degrees(alt), math.degrees(az) % 360


def devices() -> dict[tuple[str, int], dict[str, Any]]:
    alt, az = pointing(-3.15, -5.39)
    return {
        ("telescope", 0): {"connected": True, "atpark": False, "athome": False, "slewing": False, "tracking": True,
                           "rightascension": 5.5883, "declination": -5.39, "altitude": alt, "azimuth": az,
                           "sideofpier": 0, "trackingrate": 0, "sitelatitude": 40.0, "sitelongitude": 0.0,
                           "siteelevation": 500.0, "siderealtime": 2.4383},
        ("camera", 0): {"connected": True, "camerastate": 2, "ccdtemperature": -10.1, "cooleron": True,
                        "coolerpower": 48.0, "setccdtemperature": -10.0, "percentcompleted": 40},
        ("focuser", 0): {"connected": True, "position": 12450, "temperature": 4.5, "ismoving": False},
        ("filterwheel", 0): {"connected": True, "position": 1, "names": ["L", "Ha", "OIII"]},
        ("rotator", 0): {"connected": True, "position": 91.5},
        ("dome", 0): {"connected": True, "shutterstatus": 0, "azimuth": 120.0, "atpark": False, "slewing": False},
        ("safetymonitor", 0): {"connected": True, "issafe": True},
        ("observingconditions", 0): {"connected": True, "cloudcover": 10.0, "dewpoint": -2.0, "humidity": 55.0,
                                     "skyquality": 21.3, "skytemperature": -25.0, "temperature": 5.0,
                                     "windspeed": 2.4, "windgust": 4.0, "rainrate": 0.0},
        ("switch", 0): {"connected": True, "switches": [("Dew heater 1", 1.0, 0.0, 1.0), ("12 V rail", 12.1, 0.0, 15.0)]},
        ("covercalibrator", 0): {"connected": True, "coverstate": 3},
    }


class FakeAlpaca(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.devices = devices()
        self.errors: dict[tuple[str, int, str], int] = {}
        self.status = 200  # every answer (500: a broken server)
        self.body: str | None = None  # a raw answer instead of Alpaca JSON
        self.authorization: list[str | None] = []
        self.require_auth: str | None = None

    def members(self) -> set[str]:
        return {p.split("?")[0].rsplit("/", 1)[-1] for _, p in self.requests}

    async def handle(self, request: web.Request) -> web.Response:
        self.authorization.append(request.headers.get("Authorization"))
        if self.require_auth and request.headers.get("Authorization") != self.require_auth:
            return web.Response(status=401, text="no")
        if self.status != 200:
            return web.Response(status=self.status, text="broken")
        if self.body is not None:
            return web.Response(text=self.body)
        parts = request.path.strip("/").split("/")
        if request.path == "/management/v1/configureddevices":
            return self.answer([{"DeviceName": f"Example {k}", "DeviceType": k.title(), "DeviceNumber": n,
                                 "UniqueID": f"0000-{k}-{n}"} for k, n in self.devices])
        if len(parts) != 5 or parts[:2] != ["api", "v1"]:
            return web.Response(status=404, text="no such path")
        kind, number, member = parts[2], int(parts[3]), parts[4]
        dev = self.devices.get((kind, number))
        if dev is None:
            return web.Response(status=400, text="no such device")
        if (kind, number, member) in self.errors:
            return self.answer(None, self.errors[(kind, number, member)])
        if member != "connected" and not dev.get("connected"):
            return self.answer(None, 0x407)
        if kind == "switch" and member != "connected":
            switches = dev["switches"]
            if member == "maxswitch":
                return self.answer(len(switches))
            col = {"getswitchname": 0, "getswitchvalue": 1, "minswitchvalue": 2, "maxswitchvalue": 3}[member]
            return self.answer(switches[int(request.query["Id"])][col])
        if member not in dev:
            return self.answer(None, 0x400)
        return self.answer(dev[member])

    @staticmethod
    def answer(value: Any, error: int = 0) -> web.Response:
        doc = {"ClientTransactionID": 1, "ServerTransactionID": 1, "ErrorNumber": error,
               "ErrorMessage": "not implemented" if error else ""}
        if not error:
            doc["Value"] = value
        return web.json_response(doc)


def step(ra: float, dec: float, **extra: Any) -> dict[str, Any]:
    return {"Event": "GuideStep", "Host": "node1", "RADistanceRaw": ra, "DECDistanceRaw": dec, **extra}


class FakePhd2:
    """Sends the initial events on connect, then whatever ``push`` is given. Receives nothing, ever."""

    def __init__(self, state: str = "Guiding") -> None:
        self.state = state
        self.received = bytearray()
        self.connections = 0
        self.writers: list[asyncio.StreamWriter] = []
        self.server: asyncio.Server | None = None
        self.port = 0
        self.greeting: bytes | None = None  # raw bytes instead of the initial events

    async def start(self, port: int = 0) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(writer)
        if self.greeting is not None:
            writer.write(self.greeting)
        else:
            self._send(writer, {"Event": "Version", "Host": "node1", "PHDVersion": "2.6.13", "MsgVersion": 1})
            self._send(writer, {"Event": "AppState", "Host": "node1", "State": self.state})
        try:
            while data := await reader.read(4096):
                self.received += data
        except OSError:
            pass

    @staticmethod
    def _send(writer: asyncio.StreamWriter, event: dict[str, Any]) -> None:
        writer.write(json.dumps(event).encode() + b"\r\n")

    def push(self, *events: dict[str, Any]) -> None:
        for w in self.writers:
            for e in events:
                self._send(w, e)

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            for w in self.writers:
                w.close()
            self.writers.clear()
            await self.server.wait_closed()
            self.server = None

    @property
    def violations(self) -> bytes:
        return bytes(self.received)
