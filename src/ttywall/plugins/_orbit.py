"""Orbit maths for the ``satellites`` source: element sets in, positions and passes out. Pure, no I/O.

The only module that imports the ``sgp4`` package (MIT licence; extra ``ttywall[satellites]``, part of the image). It
is imported on first use, so the plugin catalogue still loads where it is missing; ``need_sgp4`` raises a plain
error telling how to install it. Everything else here is stdlib maths: TEME -> Earth-fixed rotation (polar motion
and UT1-UTC ignored, an error far below a pixel on a console), WGS84 geodetic conversions, the look angles from an
observer, a low-precision Sun and a cylindrical Earth shadow for "sunlit" and "visible".

Times are epoch seconds (UTC). The observer is a private value: callers publish only azimuth, elevation and range.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

WGS84_A = 6378.137  # km
WGS84_F = 1 / 298.257223563
E2 = WGS84_F * (2 - WGS84_F)
AU_KM = 149597870.7
JD_UNIX = 2440587.5


class OrbitError(ValueError):
    """An element set or the dependency cannot be used. The message never quotes an element set."""


def need_sgp4() -> Any:
    try:
        import sgp4.api as api  # noqa: PLC0415
        import sgp4.omm as omm  # noqa: PLC0415
    except ImportError:
        raise OrbitError("the satellites source needs the 'sgp4' package (pip install 'ttywall[satellites]'; "
                         "the container image has it)") from None
    return api, omm


# ---- element sets -------------------------------------------------------------------------------------------------


@dataclass
class Sat:
    norad: int
    name: str
    satrec: Any
    epoch: float  # epoch seconds of the element set

    def teme(self, t: float) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
        """Position (km) and velocity (km/s) in the TEME frame, or None where SGP4 gives up (decayed)."""
        jd0 = JD_UNIX + math.floor(t / 86400.0)
        err, r, v = self.satrec.sgp4(jd0, (t % 86400.0) / 86400.0)
        if err != 0 or not all(math.isfinite(x) for x in r):
            return None
        return r, v


def _epoch(satrec: Any) -> float:
    return (satrec.jdsatepoch - JD_UNIX) * 86400.0 + satrec.jdsatepochF * 86400.0


def sat_from_omm(rec: Mapping[str, Any]) -> Sat:
    """One CelesTrak GP record in the JSON (OMM) form."""
    api, omm = need_sgp4()
    try:
        sr = api.Satrec()
        fields = {k: v for k, v in rec.items() if isinstance(v, (str, int, float))}
        if isinstance(fields.get("EPOCH"), str) and "." not in fields["EPOCH"]:
            fields["EPOCH"] += ".0"  # the sgp4 reader insists on a fraction
        omm.initialize(sr, fields)
        norad = int(rec["NORAD_CAT_ID"])
    except (KeyError, TypeError, ValueError):
        raise OrbitError("an element set (OMM) is incomplete or malformed") from None
    return Sat(norad, _clean(rec.get("OBJECT_NAME"), f"SAT {norad}"), sr, _epoch(sr))


def sats_from_tle_text(text: str) -> list[Sat]:
    """Three-line (name, line 1, line 2) or two-line element sets, as pasted or served by CelesTrak (FORMAT=tle)."""
    api, _ = need_sgp4()
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n") if l.strip()]
    out: list[Sat] = []
    i = 0
    while i < len(lines):
        name = ""
        if lines[i].startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
            l1, l2 = lines[i], lines[i + 1]
            i += 2
        elif i + 2 < len(lines) and lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
            i += 3
        else:
            raise OrbitError("the element sets are not in TLE format (name, line 1, line 2)")
        if name.startswith("0 "):
            name = name[2:]
        try:
            sr = api.Satrec.twoline2rv(l1, l2)
            norad = int(l1[2:7])
        except (ValueError, TypeError):
            raise OrbitError("a TLE could not be read") from None
        out.append(Sat(norad, _clean(name, f"SAT {norad}"), sr, _epoch(sr)))
    return out


def _clean(v: Any, default: str) -> str:
    s = " ".join("".join(c if " " <= c <= "~" else " " for c in str(v or "")).split())[:24]
    return s or default


# ---- frames -------------------------------------------------------------------------------------------------------


def gmst(t: float) -> float:
    """Greenwich mean sidereal time in radians (IAU 1982)."""
    jd = JD_UNIX + t / 86400.0
    tu = (jd - 2451545.0) / 36525.0
    sec = 67310.54841 + (876600.0 * 3600 + 8640184.812866) * tu + 0.093104 * tu * tu - 6.2e-6 * tu ** 3
    return math.radians((sec % 86400.0) / 240.0)


def teme_to_ecef(r: tuple[float, float, float], t: float) -> tuple[float, float, float]:
    g = gmst(t)
    c, s = math.cos(g), math.sin(g)
    return (r[0] * c + r[1] * s, -r[0] * s + r[1] * c, r[2])


def geodetic(x: float, y: float, z: float) -> tuple[float, float, float]:
    """Earth-fixed km -> (latitude deg, longitude deg, altitude km), WGS84."""
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1 - E2))
    h = 0.0
    for _ in range(6):
        n = WGS84_A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
        h = p / max(math.cos(lat), 1e-12) - n if abs(lat) < 1.4 else z / math.sin(lat) - n * (1 - E2)
        lat = math.atan2(z, p * (1 - E2 * n / (n + h)))
    return math.degrees(lat), math.degrees(lon), h


@dataclass(frozen=True)
class Observer:
    """A private position. ``look`` is the only thing derived from it that may leave the plugin."""

    lat: float
    lon: float
    alt_km: float = 0.0

    def __post_init__(self) -> None:
        la, lo = math.radians(self.lat), math.radians(self.lon)
        n = WGS84_A / math.sqrt(1 - E2 * math.sin(la) ** 2)
        object.__setattr__(self, "_ecef", ((n + self.alt_km) * math.cos(la) * math.cos(lo),
                                           (n + self.alt_km) * math.cos(la) * math.sin(lo),
                                           (n * (1 - E2) + self.alt_km) * math.sin(la)))
        object.__setattr__(self, "_rot", (math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)))

    def enu(self, ecef: tuple[float, float, float]) -> tuple[float, float, float]:
        ox, oy, oz = self._ecef  # type: ignore[attr-defined]
        sl, cl, so, co = self._rot  # type: ignore[attr-defined]
        dx, dy, dz = ecef[0] - ox, ecef[1] - oy, ecef[2] - oz
        e = -so * dx + co * dy
        n = -sl * co * dx - sl * so * dy + cl * dz
        u = cl * co * dx + cl * so * dy + sl * dz
        return e, n, u

    def look(self, ecef: tuple[float, float, float]) -> tuple[float, float, float]:
        """(azimuth deg 0-360 from north, elevation deg, range km)."""
        e, n, u = self.enu(ecef)
        rng = math.sqrt(e * e + n * n + u * u)
        return math.degrees(math.atan2(e, n)) % 360.0, math.degrees(math.asin(max(-1.0, min(1.0, u / rng)))), rng


def sun_teme(t: float) -> tuple[float, float, float]:
    """Sun position in the (equatorial) inertial frame, km; accurate to about 0.01 degrees."""
    n = (JD_UNIX + t / 86400.0) - 2451545.0
    L = math.radians((280.460 + 0.9856474 * n) % 360.0)
    g = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = L + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    eps = math.radians(23.439 - 0.0000004 * n)
    rr = (1.00014 - 0.01671 * math.cos(g) - 0.00014 * math.cos(2 * g)) * AU_KM
    return rr * math.cos(lam), rr * math.cos(eps) * math.sin(lam), rr * math.sin(eps) * math.sin(lam)


def sunlit(r: tuple[float, float, float], t: float) -> bool:
    """Cylindrical Earth shadow."""
    s = sun_teme(t)
    sn = math.sqrt(sum(c * c for c in s))
    sh = tuple(c / sn for c in s)
    d = sum(r[i] * sh[i] for i in range(3))
    if d >= 0:
        return True
    perp = math.sqrt(max(0.0, sum(c * c for c in r) - d * d))
    return perp > WGS84_A


def sun_elevation(obs: Observer, t: float) -> float:
    s = teme_to_ecef(sun_teme(t), t)
    return obs.look(s)[1]


# ---- positions and passes -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fix:
    lat: float
    lon: float
    alt_km: float
    speed_kms: float
    sunlit: bool
    az: float | None = None
    el: float | None = None
    range_km: float | None = None


def fix(sat: Sat, t: float, obs: Observer | None) -> Fix | None:
    pv = sat.teme(t)
    if pv is None:
        return None
    r, v = pv
    ecef = teme_to_ecef(r, t)
    lat, lon, alt = geodetic(*ecef)
    az = el = rng = None
    if obs is not None:
        az, el, rng = obs.look(ecef)
    return Fix(lat, lon, alt, math.sqrt(sum(c * c for c in v)), sunlit(r, t), az, el, rng)


TRACK_BACK_S = 1500.0      # the ground track starts this long before "now"
TRACK_POINTS = 90          # points per orbit (about one a minute for a low orbit)


def period_s(sat: Sat) -> float | None:
    """Orbit period in seconds from the element set's mean motion."""
    n = float(getattr(sat.satrec, "no_kozai", 0.0) or 0.0)      # radians per minute
    return 2 * math.pi / n * 60.0 if n > 0 else None


def ground_track(sat: Sat, t0: float, ahead_s: float) -> tuple[int, float, list[list[float]]] | None:
    """Sub-satellite points ``[lat, lon]`` (rounded to 0.1 degree) from ``t0 - TRACK_BACK_S`` to
    ``t0 + one orbit + ahead_s``: ``(first time, step seconds, points)``. It depends on the element set and the time
    only, never on an observer."""
    period = period_s(sat)
    if period is None:
        return None
    step = max(30.0, round(period / TRACK_POINTS))
    start = int(t0 - TRACK_BACK_S)
    out: list[list[float]] = []
    for i in range(int((TRACK_BACK_S + period + ahead_s) // step) + 2):
        t = start + i * step
        pv = sat.teme(t)
        if pv is None:
            break
        lat, lon, _ = geodetic(*teme_to_ecef(pv[0], t))
        out.append([round(lat, 1), round(lon, 1)])
    return start, float(step), out


def elevation(sat: Sat, t: float, obs: Observer) -> float | None:
    pv = sat.teme(t)
    return None if pv is None else obs.look(teme_to_ecef(pv[0], t))[1]


@dataclass(frozen=True)
class Pass:
    norad: int
    name: str
    rise: float
    peak: float
    set: float
    max_el: float
    rise_az: float
    peak_az: float
    set_az: float
    visible: bool  # observer in darkness (Sun below 6 degrees) and the satellite sunlit at the peak
    arc: tuple[tuple[int, int], ...]  # (azimuth, elevation) every ARC_STEP seconds (at most ARC_MAX points), whole degrees


STEP = 30.0  # search step: a low pass lasts a few minutes
ARC_STEP = 30.0
BACK_COARSE = 136  # 5 min steps after the first 20 min: half a day back in all
ARC_MAX = 60  # most arc points per pass


def _bisect(sat: Sat, obs: Observer, lo: float, hi: float, level: float, rising: bool) -> float:
    """The time in [lo, hi] where the elevation crosses ``level`` (to about half a second)."""
    for _ in range(max(1, math.ceil(math.log2(max(hi - lo, 1.0) / 0.5)))):
        mid = (lo + hi) / 2
        e = elevation(sat, mid, obs)
        above = e is not None and e >= level
        if above == rising:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def _az_el(sat: Sat, t: float, obs: Observer) -> tuple[float, float] | None:
    pv = sat.teme(t)
    if pv is None:
        return None
    az, el, _ = obs.look(teme_to_ecef(pv[0], t))
    return az, el


def find_passes(sat: Sat, obs: Observer, t0: float, hours: float, min_el: float = 0.0, limit: int = 3) -> list[Pass]:
    """Passes whose peak is at least ``min_el`` degrees, from ``t0`` over ``hours`` (a pass in progress at ``t0`` is
    reported from its real rise). At most ``limit``. A decayed element set gives none."""
    out: list[Pass] = []
    end = t0 + hours * 3600
    t = t0
    prev = elevation(sat, t, obs)
    if prev is None:
        return out
    rise: float | None = None
    if prev >= 0:  # in progress: walk back to the rise (30 s steps for 20 min, then 5 min steps: a MEO pass lasts hours)
        back, ok = t0, False
        for i in range(40 + BACK_COARSE):
            dt = STEP if i < 40 else 300.0
            e = elevation(sat, back - dt, obs)
            if e is None or e < 0:
                rise, ok = _bisect(sat, obs, back - dt, back, 0.0, True), True
                break
            back -= dt
        if not ok:
            rise = None  # above for half a day (geostationary): no pass to report
    while t < end and len(out) < limit:
        nt = t + STEP
        cur = elevation(sat, nt, obs)
        if cur is None:
            return out
        if prev < 0 <= cur:
            rise = _bisect(sat, obs, t, nt, 0.0, True)
        elif prev >= 0 > cur and rise is not None:
            setting = _bisect(sat, obs, t, nt, 0.0, False)
            p = _summarise(sat, obs, rise, setting)
            if p.max_el >= min_el and setting > t0:
                out.append(p)
            rise = None
        t, prev = nt, cur
    return out


def _summarise(sat: Sat, obs: Observer, rise: float, setting: float) -> Pass:
    pts: list[tuple[float, float, float]] = []  # (t, az, el)
    step = max(ARC_STEP, (setting - rise) / ARC_MAX)  # a long (MEO) pass keeps a short arc
    t = rise
    while t < setting:
        ae = _az_el(sat, t, obs)
        if ae:
            pts.append((t, ae[0], ae[1]))
        t += step
    ae = _az_el(sat, setting, obs)
    if ae:
        pts.append((setting, ae[0], max(0.0, ae[1])))
    best = max(pts, key=lambda p: p[2]) if pts else (rise, 0.0, 0.0)
    # refine the peak around the best sample
    lo, hi = max(rise, best[0] - step), min(setting, best[0] + step)
    for _ in range(12):
        a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        ea, eb = elevation(sat, a, obs), elevation(sat, b, obs)
        if ea is None or eb is None:
            break
        if ea < eb:
            lo = a
        else:
            hi = b
    peak_t = (lo + hi) / 2
    pk = _az_el(sat, peak_t, obs) or (best[1], best[2])
    first = _az_el(sat, rise + 0.5, obs) or (0.0, 0.0)
    last = pts[-1][1] if pts else 0.0
    pv = sat.teme(peak_t)
    dark = sun_elevation(obs, peak_t) < -6.0
    lit = pv is not None and sunlit(pv[0], peak_t)
    return Pass(sat.norad, sat.name, rise, peak_t, setting, pk[1], first[0], pk[0], last, dark and lit,
                tuple((int(round(p[1])) % 360, int(round(p[2]))) for p in pts))
