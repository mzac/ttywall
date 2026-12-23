"""Where the sun and the moon are, and when (#783; docs/INTERFACES.md section 31). Standard library only, no I/O.

Times are epoch seconds (UTC), angles are degrees, latitude north positive, longitude east positive. Callers must not
publish a position: facts carry times only.

The sun is the low-precision formula of the Astronomical Almanac (about 0.01 degrees, 1950-2050). The moon is the
largest periodic terms of Meeus, "Astronomical Algorithms", ch. 47 (a few hundredths of a degree), its lit fraction
ch. 48. Checked against the U.S. Naval Observatory (tests/core/test_astro.py): phase times within 10 minutes, lit
fraction within 1 %, sunrise, sunset, solar noon, civil twilight, moonrise and moonset within 2 minutes (tested up to
80 degrees of latitude). On a day when the sun or moon only skims the horizon (near a polar day or night) a time can be
many minutes off, or the event appear or vanish. Real refraction varies by more than that. Not for navigation or safety
decisions.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

SYNODIC = 29.530588853               # mean days from new moon to new moon
MOON_NAMES = ("New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous",
              "Last quarter", "Waning crescent")
PHASE_EVENTS = ("new", "first_quarter", "full", "last_quarter")
SPRING_NEAP_DAYS = 1.5               # "springs"/"neaps": this close to the new or full moon / to a quarter
SUNRISE_ALT = -0.833                 # the upper limb on the horizon, with refraction
CIVIL_ALT = -6.0
NAUTICAL_ALT = -12.0
ASTRONOMICAL_ALT = -18.0

_RATE = 360.0 / SYNODIC              # mean growth of the elongation, degrees a day
_AU_KM = 149597870.7
_DELTA_T = 69.0                      # TT - UT in seconds (the 2020s)

# Meeus table 47.A: (D, M, M', F, longitude in 1e-6 degrees)
_LON = (
    (0, 0, 1, 0, 6288774), (2, 0, -1, 0, 1274027), (2, 0, 0, 0, 658314), (0, 0, 2, 0, 213618),
    (0, 1, 0, 0, -185116), (0, 0, 0, 2, -114332), (2, 0, -2, 0, 58793), (2, -1, -1, 0, 57066),
    (2, 0, 1, 0, 53322), (2, -1, 0, 0, 45758), (0, 1, -1, 0, -40923), (1, 0, 0, 0, -34720),
    (0, 1, 1, 0, -30383), (2, 0, 0, -2, 15327), (0, 0, 1, 2, -12528), (0, 0, 1, -2, 10980),
    (4, 0, -1, 0, 10675), (0, 0, 3, 0, 10034), (4, 0, -2, 0, 8548), (2, 1, -1, 0, -7888),
    (2, 1, 0, 0, -6766), (1, 0, -1, 0, -5163), (1, 1, 0, 0, 4987), (2, -1, 1, 0, 4036), (2, 0, 2, 0, 3994))
# Meeus table 47.B: (D, M, M', F, latitude in 1e-6 degrees)
_LAT = (
    (0, 0, 0, 1, 5128122), (0, 0, 1, 1, 280602), (0, 0, 1, -1, 277693), (2, 0, 0, -1, 173237),
    (2, 0, -1, 1, 55413), (2, 0, -1, -1, 46271), (2, 0, 0, 1, 32573), (0, 0, 2, 1, 17198),
    (2, 0, 1, -1, 9266), (0, 0, 2, -1, 8822), (2, -1, 0, -1, 8216))
# the distance, the largest terms of table 47.A: (D, M, M', F, metres)
_DIST = (
    (0, 0, 1, 0, -20905355), (2, 0, -1, 0, -3699111), (2, 0, 0, 0, -2955968), (0, 0, 2, 0, -569925),
    (2, 0, -2, 0, 246158), (2, -1, 0, 0, -204586), (2, 0, 1, 0, -170733), (2, -1, -1, 0, -152138))


# ---- the sun ---------------------------------------------------------------------------------------------------


def _sun(t: float) -> tuple[float, float, float]:
    """(apparent ecliptic longitude in radians, obliquity in radians, distance in km) of the sun."""
    n = t / 86400.0 + 2440587.5 - 2451545.0
    mean = math.radians((280.460 + 0.9856474 * n) % 360)
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = mean + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    au = 1.00014 - 0.01671 * math.cos(g) - 0.00014 * math.cos(2 * g)
    return lam, math.radians(23.439 - 0.0000004 * n), au * _AU_KM


def _gmst(t: float) -> float:
    n = t / 86400.0 + 2440587.5 - 2451545.0
    return math.radians((280.46061837 + 360.98564736629 * n) % 360)


def sun_point(t: float) -> tuple[float, float]:
    """``(lat, lon)`` over which the sun stands at ``t``."""
    lam, eps, _ = _sun(t)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    return math.degrees(dec), (math.degrees(ra - _gmst(t)) + 180) % 360 - 180


def sun_altitude(lat: float, lon: float, sun: tuple[float, float]) -> float:
    """The sun's altitude at a place, for the sub-solar point ``sun`` (no refraction)."""
    la, sl = math.radians(lat), math.radians(sun[0])
    s = math.sin(la) * math.sin(sl) + math.cos(la) * math.cos(sl) * math.cos(math.radians(lon - sun[1]))
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def _solar_noon(lon: float, day: date, tz: str) -> float:
    return solar_noon_near(lon, datetime(day.year, day.month, day.day, 12, tzinfo=_zone(tz)).timestamp())


def _bisect(f, a: float, b: float) -> float:
    """The time between ``a`` and ``b`` where ``f`` changes sign, to half a second."""
    neg = f(a) < 0
    while b - a > 0.5:
        m = (a + b) / 2
        if (f(m) < 0) == neg:
            a = m
        else:
            b = m
    return (a + b) / 2


def sun_crossings(lat: float, lon: float, day: date, tz: str,
                  altitude: float = SUNRISE_ALT) -> tuple[float | None, float | None]:
    """(when the sun rises above ``altitude``, when it sinks below it) around the solar noon of the civil ``day`` in
    ``tz``; None when it does not cross that way (polar day or night, no dark night in summer). Near a pole or a date
    line a time can fall on the neighbouring civil day."""
    noon = _solar_noon(lon, day, tz)

    def above(t: float) -> float:
        return sun_altitude(lat, lon, sun_point(t)) - altitude

    up = above(noon) >= 0
    rise = _bisect(above, noon - 43200, noon) if up and above(noon - 43200) < 0 else None
    sset = _bisect(above, noon, noon + 43200) if up and above(noon + 43200) < 0 else None
    return rise, sset


class SunTimes(NamedTuple):
    first_light: float | None        # civil dawn (sun at -6 degrees)
    sunrise: float | None
    noon: float                      # solar noon (the sun highest, whether or not it is up)
    sunset: float | None
    last_light: float | None         # civil dusk
    day_length: float | None         # seconds; 86400 in polar day, 0 in polar night, None on the days between


def sun_times(lat: float, lon: float, day: date, tz: str) -> SunTimes:
    """The sun's day at a place on the civil ``day`` in ``tz``; a member is None in polar day or night."""
    noon = _solar_noon(lon, day, tz)
    first, last = sun_crossings(lat, lon, day, tz, CIVIL_ALT)
    rise, sset = sun_crossings(lat, lon, day, tz)
    length: float | None = None
    if rise is not None and sset is not None:
        length = sset - rise
    elif rise is None and sset is None:
        length = 86400.0 if sun_altitude(lat, lon, sun_point(noon)) >= SUNRISE_ALT else 0.0
    return SunTimes(first, rise, noon, sset, last, length)


def sun_minutes(lat: float | None, lon: float | None, t: float, tz: str) -> tuple[int, int, float] | None:
    """(sunrise, sunset, now) as minutes after local midnight of ``t``'s day, or None without a place or without both
    events."""
    if lat is None or lon is None:
        return None
    z = _zone(tz)
    dt = datetime.fromtimestamp(t, z)
    rise, sset = sun_crossings(lat, lon, dt.date(), tz)
    if rise is None or sset is None:
        return None
    mid = datetime(dt.year, dt.month, dt.day, tzinfo=z).timestamp()
    return round((rise - mid) / 60), round((sset - mid) / 60), (t - mid) / 60


# ---- the moon --------------------------------------------------------------------------------------------------


def _moon(t: float) -> tuple[float, float, float]:
    """(ecliptic longitude in degrees, latitude in degrees, distance in km) of the moon."""
    c = ((t + _DELTA_T) / 86400.0 + 2440587.5 - 2451545.0) / 36525.0
    lp = 218.3164477 + 481267.88123421 * c
    args = [math.radians((a + b * c) % 360) for a, b in (
        (297.8501921, 445267.1114034), (357.5291092, 35999.0502909),
        (134.9633964, 477198.8675055), (93.2720950, 483202.0175233))]
    e = 1 - 0.002516 * c             # the eccentricity of the Earth's orbit, for the terms with M

    def total(table, fn) -> float:
        return sum(v * (e if m else 1) * fn(d * args[0] + m * args[1] + mp * args[2] + f * args[3])
                   for d, m, mp, f, v in table)

    return ((lp + total(_LON, math.sin) / 1e6) % 360, total(_LAT, math.sin) / 1e6,
            385000.56 + total(_DIST, math.cos) / 1e3)


def _elongation(t: float) -> float:
    """The moon's longitude minus the sun's, 0..360: 0 new, 90 first quarter, 180 full, 270 last quarter."""
    return (_moon(t)[0] - math.degrees(_sun(t)[0])) % 360


def _phase_near(t: float, target: float) -> float:
    """The instant near ``t`` at which the elongation is ``target`` degrees."""
    for _ in range(12):
        step = ((target - _elongation(t) + 180) % 360 - 180) / _RATE * 86400
        t += step
        if abs(step) < 0.05:
            break
    return t


def moon_phase(t: float) -> tuple[float, bool, str]:
    """(lit fraction 0..1, waxing, name) at ``t``. A principal name (New moon, Full moon, a quarter) covers 22.5
    degrees of elongation either side of the instant, about 1.8 days; ``moon_events`` has the instants."""
    lon, lat, dist = _moon(t)
    lam, _, sun_dist = _sun(t)
    e = (lon - math.degrees(lam)) % 360
    psi = math.acos(math.cos(math.radians(lat)) * math.cos(math.radians(e)))
    phase_angle = math.atan2(sun_dist * math.sin(psi), dist - sun_dist * math.cos(psi))
    return (1 + math.cos(phase_angle)) / 2, e < 180, MOON_NAMES[int(e / 45 + 0.5) % 8]


def moon_age(t: float) -> float:
    """Days since the last new moon."""
    e = _elongation(t)
    new = _phase_near(t - e / _RATE * 86400, 0.0)
    if new > t:
        new = _phase_near(new - SYNODIC * 86400, 0.0)
    return (t - new) / 86400


def moon_events(t: float, n: int = 4) -> list[tuple[str, float]]:
    """The next ``n`` principal phases after ``t`` in time order: ``(one of PHASE_EVENTS, epoch seconds)``."""
    e = _elongation(t)
    k = math.floor(e / 90) + 1
    when = _phase_near(t + (k * 90 - e) / _RATE * 86400, k * 90)
    if when <= t + 1:                # ``t`` is (within rounding) this very instant: it is not a next one
        k += 1
        when = _phase_near(when + 90 / _RATE * 86400, k * 90)
    out: list[tuple[str, float]] = []
    while len(out) < n:              # one quarter after the other: none can come twice
        out.append((PHASE_EVENTS[k % 4], when))
        k += 1
        when = _phase_near(when + 90 / _RATE * 86400, k * 90)
    return out


class SpringNeap(NamedTuple):
    state: str                       # "springs" | "neaps" | "between"
    to_springs: float                # days to the next new or full moon
    to_neaps: float                  # days to the next quarter


def spring_neap(t: float) -> SpringNeap:
    """The astronomical tide cue, from the moon's phase alone: springs at new and full moon, neaps at the quarters.
    The local "age of the tide" (the real range lags by one or two days) is not modelled: where a tide table is at
    hand, its range is the better answer."""
    e = _elongation(t)
    k = round(e / 90)
    state = "between"
    if abs(_phase_near(t + (k * 90 - e) / _RATE * 86400, k * 90) - t) <= SPRING_NEAP_DAYS * 86400:
        state = "neaps" if k % 2 else "springs"
    days = {name in ("new", "full"): (when - t) / 86400 for name, when in moon_events(t, 2)}    # they alternate
    return SpringNeap(state, days[True], days[False])


def gmst_degrees(t: float) -> float:
    """Greenwich mean sidereal time in degrees at ``t``."""
    return math.degrees(_gmst(t))


def solar_noon_near(lon: float, t: float) -> float:
    """The solar noon at ``lon`` that is nearest to ``t``."""
    for _ in range(3):
        t += ((sun_point(t)[1] - lon + 180) % 360 - 180) * 240.0
    return t


def moon_equatorial(t: float) -> tuple[float, float, float]:
    """(right ascension and declination in degrees, equator of date; distance in km) of the moon, seen from the
    Earth's centre."""
    elon, elat, dist = _moon(t)
    l, b = math.radians(elon), math.radians(elat)
    eps = _sun(t)[1]
    ra = math.atan2(math.sin(l) * math.cos(eps) - math.tan(b) * math.sin(eps), math.cos(l))
    dec = math.asin(math.sin(b) * math.cos(eps) + math.cos(b) * math.sin(eps) * math.sin(l))
    return math.degrees(ra) % 360, math.degrees(dec), dist


def _moon_position(t: float, lat: float, lon: float) -> tuple[float, float]:
    """(geocentric altitude, the altitude at which its upper limb is seen on the horizon)."""
    ra, dec, dist = moon_equatorial(t)
    ha = _gmst(t) + math.radians(lon - ra)
    la, de = math.radians(lat), math.radians(dec)
    s = math.sin(la) * math.sin(de) + math.cos(la) * math.cos(de) * math.cos(ha)
    parallax = math.degrees(math.asin(6378.14 / dist))
    return math.degrees(math.asin(max(-1.0, min(1.0, s)))), 0.7275 * parallax - 0.5667


def moon_above_horizon(t: float, lat: float, lon: float) -> float:
    """Degrees of the moon's upper limb above the horizon (parallax and refraction included): >= 0 means it is up."""
    alt, horizon = _moon_position(t, lat, lon)
    return alt - horizon


def moon_altitude(t: float, lat: float, lon: float) -> float:
    """The moon's altitude above the horizon as seen from the Earth's centre."""
    return _moon_position(t, lat, lon)[0]


def moon_times(lat: float, lon: float, midnight: float) -> tuple[float | None, float | None]:
    """(moonrise, moonset) within the 24 hours from ``midnight``; None when the moon does not cross the horizon that
    way in that span (about one day a month anywhere, and longer near the poles)."""
    def above(t: float) -> float:
        alt, horizon = _moon_position(t, lat, lon)
        return alt - horizon

    step = 1800.0
    rise = sset = None
    prev = above(midnight)
    for i in range(1, 49):
        t = midnight + i * step
        cur = above(t)
        if prev < 0 <= cur and rise is None:
            rise = _bisect(above, t - step, t)
        elif prev >= 0 > cur and sset is None:
            sset = _bisect(above, t - step, t)
        prev = cur
    return rise, sset
