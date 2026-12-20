"""A fake Tempest hub: builds the documented UDP packets with synthetic serial numbers and sends them to localhost.
It also listens on its own source port and records anything that comes back (the plugin must never send)."""

from __future__ import annotations

import json
import socket
from typing import Any

ST, HB, AR, SK = "ST-00000001", "HB-00000001", "AR-00000001", "SK-00000001"


def free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def obs_st(ts: float, *, serial: str = ST, hub: str = HB, temp: float | None = 22.4, rh: float | None = 50.0,
           pressure: float = 1000.0, avg: float = 3.0, lull: float = 1.0, gust: float = 5.0, wdir: float = 270,
           lux: float = 30000, uv: float = 4.2, solar: float = 300, rain: float = 0.0, ptype: int = 0,
           dist: float = 0, strikes: int = 0, battery: float = 2.6, interval: int = 1) -> bytes:
    row = [int(ts), lull, avg, gust, wdir, 3, pressure, temp, rh, lux, uv, solar, rain, ptype, dist, strikes, battery, interval]
    return json.dumps({"serial_number": serial, "type": "obs_st", "hub_sn": hub, "obs": [row], "firmware_revision": 129}).encode()


def obs_air(ts: float, serial: str = AR, hub: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "obs_air", "hub_sn": hub,
                       "obs": [[int(ts), 998.0, 18.5, 60.0, 2, 12, 3.4, 1]]}).encode()


def obs_sky(ts: float, serial: str = SK, hub: str = HB, rain: float = 0.5) -> bytes:
    return json.dumps({"serial_number": serial, "type": "obs_sky", "hub_sn": hub,
                       "obs": [[int(ts), 20000, 2.0, rain, 0.5, 2.5, 4.0, 90, 3.2, 1, 150, 0, 1, 3]]}).encode()


def rapid_wind(ts: float, speed: float = 4.2, wdir: float = 315, serial: str = ST, hub: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "rapid_wind", "hub_sn": hub, "ob": [int(ts), speed, wdir]}).encode()


def evt_strike(ts: float, dist: float = 5.0, energy: float = 4000, serial: str = ST, hub: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "evt_strike", "hub_sn": hub, "evt": [int(ts), dist, energy]}).encode()


def evt_precip(ts: float, serial: str = ST, hub: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "evt_precip", "hub_sn": hub, "evt": [int(ts)]}).encode()


def device_status(ts: float, *, status: int = 0, voltage: float = 2.6, serial: str = ST, hub: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "device_status", "hub_sn": hub, "timestamp": int(ts), "uptime": 90061,
                       "voltage": voltage, "firmware_revision": 165, "rssi": -62, "hub_rssi": -70,
                       "sensor_status": status, "debug": 0}).encode()


def hub_status(ts: float, serial: str = HB) -> bytes:
    return json.dumps({"serial_number": serial, "type": "hub_status", "firmware_revision": "194", "uptime": 1670133,
                       "rssi": -42, "timestamp": int(ts), "reset_flags": "BOR,PIN,POR", "seq": 48,
                       "radio_stats": [25, 1, 0, 3, 12345], "mqtt_stats": [1, 0]}).encode()


class FakeHub:
    def __init__(self, port: int) -> None:
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.setblocking(False)

    def send(self, *packets: bytes) -> None:
        for p in packets:
            self.sock.sendto(p, ("127.0.0.1", self.port))

    def received(self) -> list[Any]:
        """Anything the plugin sent back to the hub's address (must stay empty)."""
        out = []
        while True:
            try:
                out.append(self.sock.recvfrom(4096))
            except BlockingIOError:
                return out

    def close(self) -> None:
        self.sock.close()
