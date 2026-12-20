"""WeatherFlow Tempest UDP broadcasts for the weatherflow plugin (the only place that opens a socket; docs/plugins/weatherflow.md).

Listen only: the datagram protocol never sends anything. ``parse_packet`` turns one datagram into a plain dict
(metric units, as on the wire), ``Station`` keeps the latest values and the short histories, and the derived
numbers (dew point, feels like, sea-level pressure) are pure functions. Standard library only."""
from __future__ import annotations

import asyncio
import json
import math
import socket
from collections import deque
from typing import Any, Callable

MAX_DATAGRAM = 4096              # a real packet is well under 1 KiB
KNOWN = ("obs_st", "obs_air", "obs_sky", "rapid_wind", "evt_strike", "evt_precip", "device_status", "hub_status")

# sensor_status bits of device_status (Tempest UDP reference)
SENSOR_BITS = {0x1: "lightning failed", 0x2: "lightning noise", 0x4: "lightning disturber", 0x8: "pressure failed",
               0x10: "temperature failed", 0x20: "humidity failed", 0x40: "wind failed", 0x80: "rain failed",
               0x100: "light/UV failed"}
FAILED_BITS = (0x1, 0x8, 0x10, 0x20, 0x40, 0x80, 0x100)    # a failed sensor; noise and disturber are only notes
POWER_BOOSTER_DEPLETED = 0x8000
DOCUMENTED_BITS = 0x1FF | POWER_BOOSTER_DEPLETED
# a failed-sensor flag counts only when the latest observation carries no usable value for that sensor
SENSOR_VALUES = {0x1: ("strike_count",), 0x8: ("pressure",), 0x10: ("temp",), 0x20: ("humidity",),
                 0x40: ("wind_lull", "wind_avg", "wind_gust"), 0x80: ("rain",), 0x100: ("illuminance", "uv", "solar")}


def sensor_report(status: int, obs: Any) -> tuple[list[str], list[str], int]:
    """``(failed, notes, raw)``: failed = flagged sensors whose value is null in ``obs`` (the latest observation, or
    None); notes = lightning noise/disturber flags; raw = the undocumented bits (never a problem)."""
    failed = []
    if obs:
        for bit in FAILED_BITS:
            keys = [k for k in SENSOR_VALUES[bit] if k in obs]
            if status & bit and keys and any(obs[k] is None for k in keys):
                failed.append(SENSOR_BITS[bit])
    if status & POWER_BOOSTER_DEPLETED:
        failed.append("power booster depleted")
    notes = [SENSOR_BITS[b] for b in (0x2, 0x4) if status & b]
    return failed, notes, status & ~DOCUMENTED_BITS


def _num(v: Any, lo: float, hi: float) -> float | None:
    """A finite number within [lo, hi], else None (null on the wire = the sensor has no value)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and lo <= f <= hi else None


def _ts(v: Any) -> float:
    t = _num(v, 946_684_800, 4_102_444_800)      # 2000 .. 2100
    if t is None:
        raise ValueError("bad timestamp")
    return t


def _row(obs: Any, n: int) -> list[Any]:
    if not isinstance(obs, list) or not obs or not isinstance(obs[0], list) or len(obs[0]) < n:
        raise ValueError("bad obs array")
    return obs[0]


def parse_packet(data: bytes) -> dict[str, Any]:
    """One datagram -> ``{"type", "serial", "hub", ...}`` (wire units); ValueError for anything else."""
    if len(data) > MAX_DATAGRAM:
        raise ValueError("datagram too large")
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("not JSON") from None
    if not isinstance(doc, dict):
        raise ValueError("not an object")
    kind = doc.get("type")
    if kind not in KNOWN:
        raise ValueError("unknown message type")
    serial = doc.get("serial_number")
    if not isinstance(serial, str) or not (1 <= len(serial) <= 32) or not serial.isprintable():
        raise ValueError("no serial number")
    hub = doc.get("hub_sn")
    hub = hub if isinstance(hub, str) and len(hub) <= 32 and hub.isprintable() else None
    out: dict[str, Any] = {"type": kind, "serial": serial, "hub": hub}
    if kind == "obs_st":
        r = _row(doc.get("obs"), 18)
        out.update(ts=_ts(r[0]), wind_lull=_num(r[1], 0, 100), wind_avg=_num(r[2], 0, 100), wind_gust=_num(r[3], 0, 150),
                   wind_dir=_num(r[4], 0, 360), pressure=_num(r[6], 300, 1100), temp=_num(r[7], -90, 70),
                   humidity=_num(r[8], 0, 100), illuminance=_num(r[9], 0, 250_000), uv=_num(r[10], 0, 30),
                   solar=_num(r[11], 0, 2000), rain=_num(r[12], 0, 500), precip_type=_num(r[13], 0, 3),
                   strike_dist=_num(r[14], 0, 100), strike_count=_num(r[15], 0, 100_000), battery=_num(r[16], 0, 10),
                   interval=_num(r[17], 1, 60))
    elif kind == "obs_air":
        r = _row(doc.get("obs"), 8)
        out.update(ts=_ts(r[0]), pressure=_num(r[1], 300, 1100), temp=_num(r[2], -90, 70), humidity=_num(r[3], 0, 100),
                   strike_count=_num(r[4], 0, 100_000), strike_dist=_num(r[5], 0, 100), battery=_num(r[6], 0, 10),
                   interval=_num(r[7], 1, 60))
    elif kind == "obs_sky":
        r = _row(doc.get("obs"), 14)
        out.update(ts=_ts(r[0]), illuminance=_num(r[1], 0, 250_000), uv=_num(r[2], 0, 30), rain=_num(r[3], 0, 500),
                   wind_lull=_num(r[4], 0, 100), wind_avg=_num(r[5], 0, 100), wind_gust=_num(r[6], 0, 150),
                   wind_dir=_num(r[7], 0, 360), battery=_num(r[8], 0, 10), interval=_num(r[9], 1, 60),
                   solar=_num(r[10], 0, 2000), precip_type=_num(r[12], 0, 3))
    elif kind == "rapid_wind":
        ob = doc.get("ob")
        if not isinstance(ob, list) or len(ob) < 3:
            raise ValueError("bad ob array")
        out.update(ts=_ts(ob[0]), speed=_num(ob[1], 0, 150), dir=_num(ob[2], 0, 360))
        if out["speed"] is None:
            raise ValueError("bad wind speed")
    elif kind == "evt_strike":
        ev = doc.get("evt")
        if not isinstance(ev, list) or len(ev) < 3:
            raise ValueError("bad evt array")
        out.update(ts=_ts(ev[0]), distance=_num(ev[1], 0, 100), energy=_num(ev[2], 0, 1e12))
    elif kind == "evt_precip":
        ev = doc.get("evt")
        if not isinstance(ev, list) or not ev:
            raise ValueError("bad evt array")
        out.update(ts=_ts(ev[0]))
    else:  # device_status, hub_status
        out.update(ts=_ts(doc.get("timestamp")), uptime=_num(doc.get("uptime"), 0, 1e10), rssi=_num(doc.get("rssi"), -150, 20))
        if kind == "device_status":
            status = doc.get("sensor_status")
            out.update(voltage=_num(doc.get("voltage"), 0, 10), hub_rssi=_num(doc.get("hub_rssi"), -150, 20),
                       sensor_status=int(status) if isinstance(status, int) and not isinstance(status, bool) and 0 <= status < 1 << 32 else 0,
                       firmware=str(doc.get("firmware_revision", ""))[:16] or None)
        else:
            fw = doc.get("firmware_revision")
            out["firmware"] = str(fw)[:16] if fw is not None else None
    return out


# ---- derived values ----------------------------------------------------------------------------------------------


def dew_point(t: float | None, rh: float | None) -> float | None:
    """Magnus formula, degrees C."""
    if t is None or rh is None or rh <= 0:
        return None
    a, b = 17.62, 243.12
    g = math.log(rh / 100.0) + a * t / (b + t)
    return b * g / (a - g)


def heat_index(t: float, rh: float) -> float:
    """NWS Rothfusz regression, in and out as degrees C."""
    f = t * 9 / 5 + 32
    hi = (-42.379 + 2.04901523 * f + 10.14333127 * rh - 0.22475541 * f * rh - 6.83783e-3 * f * f
          - 5.481717e-2 * rh * rh + 1.22874e-3 * f * f * rh + 8.5282e-4 * f * rh * rh - 1.99e-6 * f * f * rh * rh)
    return (hi - 32) * 5 / 9


def wind_chill(t: float, v_kmh: float) -> float:
    """Environment Canada / NWS wind chill, degrees C, wind in km/h."""
    p = v_kmh ** 0.16
    return 13.12 + 0.6215 * t - 11.37 * p + 0.3965 * t * p


def feels_like(t: float | None, rh: float | None, wind_ms: float | None) -> float | None:
    """Heat index from 26.7 C (80 F) with humidity of 40 % or more, wind chill at 10 C or less with wind above 4.8 km/h,
    the plain temperature in between."""
    if t is None:
        return None
    if t >= 26.7 and rh is not None and rh >= 40:
        return max(t, heat_index(t, rh))
    if t <= 10 and wind_ms is not None and wind_ms * 3.6 > 4.8:
        return min(t, wind_chill(t, wind_ms * 3.6))
    return t


def sea_level(p_station: float | None, t: float | None, elevation_m: float | None) -> float | None:
    """Station pressure reduced to sea level (hypsometric formula); the station pressure when no elevation is known."""
    if p_station is None or not elevation_m or t is None:
        return p_station
    return p_station * (1 - 0.0065 * elevation_m / (t + 0.0065 * elevation_m + 273.15)) ** -5.257


COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")


def compass(deg: float | None, points: int = 16) -> str:
    if deg is None:
        return ""
    step = 360 / points
    i = int(((deg % 360) + step / 2) // step) % points
    return COMPASS[i * (16 // points)]


# ---- the listener ------------------------------------------------------------------------------------------------


class Listener(asyncio.DatagramProtocol):
    """Receive-only UDP endpoint: ``on_packet(data, addr)`` per datagram. It has no ``sendto`` call anywhere."""

    def __init__(self, on_packet: Callable[[bytes, Any], None]) -> None:
        self.on_packet = on_packet
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.on_packet(data, addr)

    def error_received(self, exc: Exception) -> None:   # an ICMP error cannot happen without sending; ignore
        pass

    def close(self) -> None:
        if self.transport is not None:
            self.transport.close()


async def listen(host: str, port: int, on_packet: Callable[[bytes, Any], None]) -> Listener:
    """Bind ``host``:``port`` (shared with other listeners on the host: SO_REUSEADDR) and start receiving."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setblocking(False)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    proto = Listener(on_packet)
    await loop.create_datagram_endpoint(lambda: proto, sock=sock)
    return proto


class Ring:
    """A bounded list of (time, value) with a time window."""

    def __init__(self, maxlen: int) -> None:
        self.d: deque[tuple[float, Any]] = deque(maxlen=maxlen)

    def add(self, t: float, v: Any) -> None:
        self.d.append((t, v))

    def since(self, t0: float) -> list[tuple[float, Any]]:
        return [x for x in self.d if x[0] >= t0]
