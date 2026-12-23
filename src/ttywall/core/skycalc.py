"""The night sky for an observer (#797): planets, fixed objects, Jupiter's moons and time windows. Standard library only,
no I/O; sun and moon come from ``core.astro``.

Times are epoch seconds (UTC), angles are degrees. Planets: the Keplerian elements of E. M. Standish, "Approximate
Positions of the Planets" (JPL, https://ssd.jpl.nasa.gov/planets/approx_pos.html, table 1, valid 1800-2050), geocentric
with light time, precessed to the equator of date (IAU 1976, Meeus ch. 21). Nutation and aberration (under 1 arc minute)
are left out. Jupiter's moons: Meeus, "Astronomical Algorithms", ch. 44, the low-accuracy method. Checked against JPL
Horizons (tests/core/test_skycalc.py): planets within a quarter of a degree, altitudes within 0.2 degrees. Good for
altitude curves and a sky plot, not for pointing a telescope. Callers must not publish a position.
"""
from __future__ import annotations

import math
from typing import Callable

from ttywall.core import astro

PLANETS = ("Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune")
PLANET_HORIZON = -0.5667       # a point on the horizon, lifted by refraction
STAR_HORIZON = -0.5667
JUPITER_MOONS = ("Io", "Europa", "Ganymede", "Callisto")

# Standish table 1: a (au), e, I, L, long. of perihelion, long. of node (degrees) and their rates per century
_ELEMENTS = {
    "Mercury": ((0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593),
                (0.00000037, 0.00001906, -0.00594749, 149472.67411175, 0.16047689, -0.12534081)),
    "Venus": ((0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255),
              (0.00000390, -0.00004107, -0.00078890, 58517.81538729, 0.00268329, -0.27769418)),
    "Earth": ((1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0),       # Earth-Moon barycentre
              (0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0)),
    "Mars": ((1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891),
             (0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343)),
    "Jupiter": ((5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909),
                (-0.00011607, -0.00013253, -0.00183714, 3034.74612775, 0.21252668, 0.20469106)),
    "Saturn": ((9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448),
               (-0.00125060, -0.00050991, 0.00193609, 1222.49362201, -0.41897216, -0.28867794)),
    "Uranus": ((19.18916464, 0.04725744, 0.77263783, 313.23810451, 170.95427630, 74.01692503),
               (-0.00196176, -0.00004397, -0.00242939, 428.48202785, 0.40805281, 0.04240589)),
    "Neptune": ((30.06992276, 0.00859048, 1.77004347, -55.12002969, 44.96476227, 131.78422574),
                (0.00026291, 0.00005105, 0.00035372, 218.45945325, -0.32241464, -0.00508664)),
}
_OBLIQUITY_J2000 = math.radians(23.43928)
_LIGHT_DAYS_PER_AU = 0.0057755183
_DELTA_T = 69.0


def _julian(t: float) -> float:
    return t / 86400.0 + 2440587.5


def _helio(name: str, centuries: float) -> tuple[float, float, float]:
    base, rate = _ELEMENTS[name]
    a, e, inc, lon, peri, node = (v + r * centuries for v, r in zip(base, rate))
    m = math.radians((lon - peri + 180) % 360 - 180)
    ecc = m + e * math.sin(m)
    for _ in range(8):
        ecc -= (ecc - e * math.sin(ecc) - m) / (1 - e * math.cos(ecc))
    x, y = a * (math.cos(ecc) - e), a * math.sqrt(1 - e * e) * math.sin(ecc)
    w, o, i = math.radians(peri - node), math.radians(node), math.radians(inc)
    cw, sw, co, so, ci, si = math.cos(w), math.sin(w), math.cos(o), math.sin(o), math.cos(i), math.sin(i)
    return ((cw * co - sw * so * ci) * x + (-sw * co - cw * so * ci) * y,
            (cw * so + sw * co * ci) * x + (-sw * so + cw * co * ci) * y,
            sw * si * x + cw * si * y)


def planet_j2000(name: str, t: float) -> tuple[float, float, float]:
    """(right ascension, declination in degrees, J2000; distance in au) of a planet seen from the Earth."""
    days = _julian(t + _DELTA_T) - 2451545.0
    earth = _helio("Earth", days / 36525.0)
    light = 0.0
    for _ in range(2):
        p = _helio(name, (days - light) / 36525.0)
        x, y, z = (p[k] - earth[k] for k in range(3))
        dist = math.sqrt(x * x + y * y + z * z)
        light = dist * _LIGHT_DAYS_PER_AU
    ye = y * math.cos(_OBLIQUITY_J2000) - z * math.sin(_OBLIQUITY_J2000)
    ze = y * math.sin(_OBLIQUITY_J2000) + z * math.cos(_OBLIQUITY_J2000)
    return math.degrees(math.atan2(ye, x)) % 360, math.degrees(math.asin(ze / dist)), dist


def precess(ra: float, dec: float, t: float) -> tuple[float, float]:
    """J2000 right ascension and declination (degrees) at the mean equator and equinox of ``t``."""
    c = (_julian(t) - 2451545.0) / 36525.0
    zeta = math.radians((2306.2181 * c + 0.30188 * c * c + 0.017998 * c ** 3) / 3600)
    z = math.radians((2306.2181 * c + 1.09468 * c * c + 0.018203 * c ** 3) / 3600)
    theta = math.radians((2004.3109 * c - 0.42665 * c * c - 0.041833 * c ** 3) / 3600)
    a0, d0 = math.radians(ra), math.radians(dec)
    a = math.cos(d0) * math.sin(a0 + zeta)
    b = math.cos(theta) * math.cos(d0) * math.cos(a0 + zeta) - math.sin(theta) * math.sin(d0)
    s = math.sin(theta) * math.cos(d0) * math.cos(a0 + zeta) + math.cos(theta) * math.sin(d0)
    return math.degrees(math.atan2(a, b) + z) % 360, math.degrees(math.asin(max(-1.0, min(1.0, s))))


def planet_position(name: str, t: float) -> tuple[float, float]:
    """(right ascension, declination) of date of a planet."""
    ra, dec, _ = planet_j2000(name, t)
    return precess(ra, dec, t)


def altaz(ra: float, dec: float, lat: float, lon: float, t: float) -> tuple[float, float]:
    """(altitude, azimuth from north through east) of equatorial coordinates of date; no refraction."""
    ha = math.radians(astro.gmst_degrees(t) + lon - ra)
    de, la = math.radians(dec), math.radians(lat)
    s = math.sin(de) * math.sin(la) + math.cos(de) * math.cos(la) * math.cos(ha)
    az = math.atan2(-math.cos(de) * math.sin(ha),
                    math.sin(de) * math.cos(la) - math.cos(de) * math.sin(la) * math.cos(ha))
    return math.degrees(math.asin(max(-1.0, min(1.0, s)))), math.degrees(az) % 360


def moon_altaz(lat: float, lon: float, t: float) -> tuple[float, float]:
    """The moon's altitude (as seen from the surface: parallax included) and azimuth."""
    ra, dec, dist = astro.moon_equatorial(t)
    alt, az = altaz(ra, dec, lat, lon, t)
    return alt - math.degrees(math.asin(6378.14 / dist)) * math.cos(math.radians(alt)), az


def separation(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    a1, d1, a2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def transit(position: Callable[[float], tuple[float, float]], lon: float, t0: float, t1: float) -> float | None:
    """When the object (``position(t)`` -> ra, dec) crosses the meridian between ``t0`` and ``t1``, or None."""
    day = 86400.0 / 1.00273790935                     # a sidereal day
    ha = (astro.gmst_degrees(t0) + lon - position(t0)[0]) % 360
    t = t0 + (360 - ha) / 360 * day
    for _ in range(4):
        t -= ((astro.gmst_degrees(t) + lon - position(t)[0] + 180) % 360 - 180) / 360 * day
    if t < t0:
        t += day
    return t if t <= t1 else None


def windows(f: Callable[[float], float], t0: float, t1: float, step: float = 600.0) -> list[tuple[float, float]]:
    """The spans of ``t0``..``t1`` in which ``f(t) >= 0`` (crossings to half a second; an excursion shorter than
    ``step`` can be missed)."""
    out: list[tuple[float, float]] = []
    prev_t, prev = t0, f(t0) >= 0
    start = t0 if prev else None
    while prev_t < t1:
        t = min(prev_t + step, t1)
        cur = f(t) >= 0
        if cur != prev:
            a, b = prev_t, t
            while b - a > 0.5:
                m = (a + b) / 2
                if (f(m) >= 0) == prev:
                    a = m
                else:
                    b = m
            if cur:
                start = b
            else:
                out.append((start, a))     # type: ignore[arg-type]
                start = None
        prev_t, prev = t, cur
    if start is not None:
        out.append((start, t1))
    return out


def intersect(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out = []
    for a0, a1 in a:
        for b0, b1 in b:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi > lo:
                out.append((lo, hi))
    return sorted(out)


def total(spans: list[tuple[float, float]]) -> float:
    return sum(b - a for a, b in spans)


def jupiter_moons(t: float) -> list[tuple[str, float, float]]:
    """``(name, x, z)`` of Io, Europa, Ganymede and Callisto in Jupiter radii: x is positive to the WEST of the
    planet, z negative is beyond Jupiter (Meeus' sense: positive z is nearer to us than the planet)."""
    d = _julian(t + _DELTA_T) - 2451545.0
    rad = math.radians
    v = rad(172.74 + 0.00111588 * d)
    m = rad(357.529 + 0.9856003 * d)
    n = rad(20.020 + 0.0830853 * d + 0.329 * math.sin(v))
    j = 66.115 + 0.9025179 * d - 0.329 * math.sin(v)
    a = 1.915 * math.sin(m) + 0.020 * math.sin(2 * m)
    b = 5.555 * math.sin(n) + 0.168 * math.sin(2 * n)
    k = rad(j + a - b)
    earth = 1.00014 - 0.01671 * math.cos(m) - 0.00014 * math.cos(2 * m)
    jup = 5.20872 - 0.25208 * math.cos(n) - 0.00611 * math.cos(2 * n)
    delta = math.sqrt(jup * jup + earth * earth - 2 * jup * earth * math.cos(k))
    psi = math.degrees(math.asin(earth / delta * math.sin(k)))
    dd = d - delta / 173
    u = [163.8069 + 203.4058646 * dd + psi - b, 358.4140 + 101.2916335 * dd + psi - b,
         5.7176 + 50.2345180 * dd + psi - b, 224.8092 + 21.4879800 * dd + psi - b]
    g = 331.18 + 50.310482 * dd
    h = 87.45 + 21.569231 * dd
    corr = (0.473 * math.sin(rad(2 * (u[0] - u[1]))), 1.065 * math.sin(rad(2 * (u[1] - u[2]))),
            0.165 * math.sin(rad(g)), 0.843 * math.sin(rad(h)))
    radius = (5.9057 - 0.0244 * math.cos(rad(2 * (u[0] - u[1]))), 9.3966 - 0.0882 * math.cos(rad(2 * (u[1] - u[2]))),
              14.9883 - 0.0216 * math.cos(rad(g)), 26.3627 - 0.1939 * math.cos(rad(h)))
    return [(name, radius[i] * math.sin(rad(u[i] + corr[i])), radius[i] * math.cos(rad(u[i] + corr[i])))
            for i, name in enumerate(JUPITER_MOONS)]
