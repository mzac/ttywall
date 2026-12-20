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
    return parse_doc(doc)


def parse_doc(doc: Any) -> dict[str, Any]:
    """One decoded message (a UDP datagram, or a WebSocket message of the cloud API with a serial number added)."""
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


# ---- wind statistics, pressure tendency, rain rate, sun (pure functions, local only) ------------------------------


KN_PER_MS = 1.9438445
BEAUFORT_KN = (1, 4, 7, 11, 17, 22, 28, 34, 41, 48, 56, 64)     # lower edges of Beaufort 1..12 in knots


def beaufort(ms: float | None) -> int | None:
    if ms is None:
        return None
    kn = ms * KN_PER_MS
    return sum(1 for e in BEAUFORT_KN if kn >= e)


def band_of(ms: float) -> int:
    """Speed band of the rose: 0 Beaufort 0-2, 1 Beaufort 3-4, 2 Beaufort 5-6, 3 Beaufort 7 and more."""
    b = beaufort(ms) or 0
    return 0 if b <= 2 else 1 if b <= 4 else 2 if b <= 6 else 3


def mean_dir(samples: list[tuple[float, float]]) -> float | None:
    """Vector mean direction of (speed, direction) samples, weighted by speed; None without wind."""
    x = sum(s * math.sin(math.radians(d)) for s, d in samples)
    y = sum(s * math.cos(math.radians(d)) for s, d in samples)
    if not samples or math.hypot(x, y) < 1e-9:
        return None
    return math.degrees(math.atan2(x, y)) % 360


def dir_range(dirs: list[float]) -> tuple[float, float, float] | None:
    """The circular range of directions: (from, to, swing). The swing is 360 minus the largest gap between sorted
    directions; from is where the arc starts clockwise."""
    if not dirs:
        return None
    ds = sorted(d % 360 for d in dirs)
    gaps = [((ds[i + 1] if i + 1 < len(ds) else ds[0] + 360) - ds[i], i) for i in range(len(ds))]
    gap, i = max(gaps)
    return ds[(i + 1) % len(ds)], ds[i], 360.0 - gap


def wind_variable(mean_ms: float | None, swing: float | None) -> bool:
    """ICAO (Annex 3) rule: the direction is variable when it swings 60 degrees or more over the 10 minutes; calm
    (under 1 kt) is never variable. A steady light wind is not variable."""
    if mean_ms is None or mean_ms * KN_PER_MS < 1:
        return False
    return (swing or 0) >= 60


def variable_text(mean_ms: float, frm: float, to: float, swing: float) -> str:
    """The METAR group of a variable wind: ``VRB`` under 3 kt or with a swing of 180 degrees or more, else
    ``dddVddd`` (the extreme directions, clockwise)."""
    if mean_ms * KN_PER_MS < 3 or swing >= 180:
        return "VRB"
    return f"{int(round(frm)) % 360:03d}V{int(round(to)) % 360:03d}"


def tendency_word(change_3h: float | None) -> str:
    """Shipping-forecast words for a 3 hour change in hPa: steady (under 0.1), rising/falling slowly (to 1.5),
    rising/falling (to 3.5), quickly (to 6), very rapidly (more)."""
    if change_3h is None:
        return ""
    a = abs(change_3h)
    if a < 0.1:
        return "steady"
    word = "slowly" if a <= 1.55 else "" if a <= 3.55 else "quickly" if a <= 6.05 else "very rapidly"
    return ("rising" if change_3h > 0 else "falling") + (" " + word if word else "")


def tendency_code(p3: float | None, p_mid: float | None, p0: float | None, eps: float = 0.1) -> int | None:
    """WMO code table 0200 (characteristic of pressure tendency, 0-8) from the pressure 3 h ago, 1.5 h ago and now
    (hPa). The two halves of the 3 hours are compared; a change of ``eps`` hPa or less over a half is steady."""
    if p3 is None or p_mid is None or p0 is None:
        return None
    a, b = p_mid - p3, p0 - p_mid
    d = a + b
    if abs(d) < eps:                                 # the same as 3 h ago
        if a > eps and b < -eps:
            return 0
        if a < -eps and b > eps:
            return 5
        return 4
    if d > 0:                                        # higher
        if a > eps and b < -eps:
            return 0
        if a > eps and b >= -eps and b <= a / 2:
            return 1
        if (a <= eps and b > eps) or (a < -eps and b > eps) or (a > eps and b > 2 * a):
            return 3
        return 2
    if a < -eps and b > eps:                         # lower
        return 5
    if a < -eps and b <= eps and b >= a / 2:
        return 6
    if (a > -eps and b < -eps) or (a > eps and b < -eps) or (a < -eps and b < 2 * a):
        return 8
    return 7


RAIN_BANDS = ((0.0, "none"), (2.5, "light"), (7.6, "moderate"), (50.0, "heavy"))


def rain_band(rate_mm_h: float | None) -> str:
    """AMS classes: light up to 2.5 mm/h, moderate to 7.6, heavy to 50, violent above."""
    if rate_mm_h is None:
        return ""
    if rate_mm_h <= 0:
        return "none"
    for edge, name in RAIN_BANDS[1:]:
        if rate_mm_h <= edge:
            return name
    return "violent"


def _sun_params(ts: float) -> tuple[float, float]:
    """(declination in radians, equation of time in minutes) at ``ts`` (NOAA general solar position equations)."""
    jd = ts / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360
    m = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = (math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t)) + math.sin(2 * m) * (0.019993 - 0.000101 * t)
         + math.sin(3 * m) * 0.000289)
    omega = math.radians(125.04 - 1934.136 * t)
    app = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    decl = math.asin(math.sin(eps) * math.sin(app))
    y = math.tan(eps / 2) ** 2
    l0r = math.radians(l0)
    eq = 4 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(m) + 4 * e * y * math.sin(m) * math.cos(2 * l0r)
                          - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * m))
    return decl, eq


def sun_altitude(ts: float, lat: float, lon: float) -> float:
    """Height of the sun above the horizon in degrees (no refraction), east longitude positive."""
    decl, eq = _sun_params(ts)
    minutes = (ts % 86400) / 60.0
    ha = math.radians(((minutes + eq + 4 * lon) % 1440) / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cz))))


def sun_times(ref_ts: float, lat: float, lon: float) -> dict[str, Any]:
    """Sunrise, solar noon and sunset (UTC epoch seconds) of the day around ``ref_ts`` (its local noon). ``rise`` and
    ``set`` are None in polar day or night; ``polar`` is then ``"day"`` or ``"night"``."""
    decl, eq = _sun_params(ref_ts)
    day0 = (ref_ts // 86400) * 86400
    noon = day0 + (720 - 4 * lon - eq) * 60
    while noon - ref_ts > 43200:
        noon -= 86400
    while ref_ts - noon > 43200:
        noon += 86400
    la = math.radians(lat)
    cosha = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    if cosha >= 1:
        return {"rise": None, "noon": noon, "set": None, "polar": "night"}
    if cosha <= -1:
        return {"rise": None, "noon": noon, "set": None, "polar": "day"}
    ha = math.degrees(math.acos(cosha))
    return {"rise": noon - ha * 240, "noon": noon, "set": noon + ha * 240, "polar": ""}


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
