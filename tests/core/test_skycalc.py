"""core/skycalc.py against JPL Horizons (https://ssd.jpl.nasa.gov/horizons/, public): typed from observer tables,
times UT. Geocentric: quantities 1 (astrometric RA/Dec, J2000) and 2 (apparent, of date). Topocentric: quantity 4,
airless apparent azimuth and elevation. Rise, transit and set: R_T_S_ONLY=TVH, refracted. The places are documentation
points on the Greenwich meridian (0 N, 45 N, 45 S, 80 N)."""
import math
from datetime import datetime, timezone

import pytest

from ttywall.core import astro, skycalc as S

# date 00:00 UT, planet, J2000 RA, Dec, of-date RA, Dec (degrees)
GEOCENTRIC = [
    ("2026-03-20", "Mercury", 339.36521, -7.40733, 339.70456, -7.27289),
    ("2026-03-20", "Venus", 15.51179, 5.64707, 15.84795, 5.78682),
    ("2026-03-20", "Mars", 345.06653, -7.54114, 345.40405, -7.40210),
    ("2026-03-20", "Jupiter", 106.15626, 22.96957, 106.55538, 22.93057),
    ("2026-03-20", "Saturn", 4.22804, -0.48330, 4.56024, -0.33919),
    ("2026-03-20", "Uranus", 55.69940, 19.52352, 56.07653, 19.60719),
    ("2026-03-20", "Neptune", 1.79287, -0.64663, 2.12511, -0.50229),
    ("2027-02-10", "Mercury", 336.57944, -7.39096, 336.93255, -7.25386),
    ("2027-02-10", "Venus", 277.50523, -21.27353, 277.90992, -21.25549),
    ("2027-02-10", "Mars", 157.66083, 14.12831, 158.03138, 13.98591),
    ("2027-02-10", "Jupiter", 144.51001, 15.23841, 144.89035, 15.11346),
    ("2027-02-10", "Saturn", 10.74845, 2.10941, 11.09656, 2.25769),
    ("2027-02-10", "Uranus", 59.20392, 20.28992, 59.60365, 20.36937),
    ("2027-02-10", "Neptune", 2.54880, -0.37253, 2.89527, -0.22215),
    ("2031-08-15", "Mercury", 137.80711, 11.69275, 138.23492, 11.56135),
    ("2031-08-15", "Venus", 135.58939, 8.66705, 136.01161, 8.54030),
    ("2031-08-15", "Mars", 230.86573, -20.70033, 231.32763, -20.81099),
    ("2031-08-15", "Jupiter", 257.73782, -22.65891, 258.22231, -22.69463),
    ("2031-08-15", "Saturn", 79.55874, 21.59668, 80.03430, 21.62663),
    ("2031-08-15", "Uranus", 85.43601, 23.49396, 85.91874, 23.50576),
    ("2031-08-15", "Neptune", 14.41659, 4.43676, 14.83237, 4.60974),
]
MOON = [("2026-03-20", 9.66568, 7.25531), ("2027-02-10", 357.34992, 2.40985), ("2031-08-15", 107.80049, 18.39457)]

# time, latitude, body, azimuth, elevation
TOPOCENTRIC = [
    ("2027-02-10 22:00", 0, "Moon", 277.927867, -13.822814),
    ("2027-02-10 22:00", 0, "Venus", 152.453764, -65.874178),
    ("2027-02-10 22:00", 0, "Mars", 71.009413, 41.441556),
    ("2027-02-10 22:00", 0, "Jupiter", 64.167501, 53.133419),
    ("2027-02-10 22:00", 0, "Saturn", 272.326796, -9.569777),
    ("2027-02-10 20:00", 45, "Moon", 263.704175, 15.576695),
    ("2027-02-10 20:00", 45, "Mars", 88.854392, 19.009298),
    ("2027-02-10 20:00", 45, "Jupiter", 97.427536, 28.869561),
    ("2027-02-10 20:00", 45, "Saturn", 256.822231, 16.001927),
    ("2026-03-20 03:00", -45, "Moon", 134.002556, -44.873623),
    ("2026-03-20 03:00", -45, "Venus", 141.250784, -44.477848),
    ("2026-03-20 03:00", -45, "Mars", 119.464808, -16.832231),
    ("2026-03-20 03:00", -45, "Jupiter", 269.232612, -34.199490),
    ("2026-12-21 18:00", 80, "Moon", 122.359828, 29.293885),
    ("2026-12-21 18:00", 80, "Mars", 19.027325, 1.780520),
    ("2026-12-21 18:00", 80, "Jupiter", 30.081824, 4.756390),
    ("2026-12-21 18:00", 80, "Saturn", 171.809620, 10.790770),
]

# date, latitude, planet, rise, transit, set (None: not typed), elevation at transit
RTS = [
    ("2027-02-10", 45, "Venus", "04:41", "09:13", "13:46", 23.78),
    ("2027-02-10", 45, "Mars", "18:08", "01:13", "08:13", 59.00),
    ("2027-02-10", 45, "Jupiter", "17:11", "00:21", "07:26", 60.12),
    ("2027-02-10", 45, "Saturn", "09:12", "15:23", "21:35", 47.30),
    ("2026-03-20", 0, "Venus", "07:12", "13:14", "19:16", 83.94),
    ("2026-03-20", 0, "Jupiter", "13:12", "19:13", "01:19", 67.08),
    ("2027-04-12", -45, "Venus", "03:43", "10:06", "16:29", 49.96),
    ("2027-04-12", -45, "Mars", "15:25", "20:17", "01:12", 28.13),
    ("2027-04-12", -45, "Saturn", "06:07", "11:49", "17:31", 39.92),
]


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("day,name,ra0,dec0,ra,dec", GEOCENTRIC)
def test_planets_against_horizons(day, name, ra0, dec0, ra, dec):
    t = epoch(day)
    got = S.planet_j2000(name, t)
    assert S.separation(got[0], got[1], ra0, dec0) < 0.25          # Standish table 1: up to 10' for Saturn
    assert S.separation(*S.planet_position(name, t), ra, dec) < 0.25


@pytest.mark.parametrize("day,name,ra0,dec0,ra,dec", GEOCENTRIC)
def test_precession_alone(day, name, ra0, dec0, ra, dec):
    """J2000 to the equator of date, on Horizons' own values: what is left is nutation and aberration."""
    assert S.separation(*S.precess(ra0, dec0, epoch(day)), ra, dec) < 0.02


@pytest.mark.parametrize("day,ra,dec", MOON)
def test_moon_position(day, ra, dec):
    got = astro.moon_equatorial(epoch(day))
    assert S.separation(got[0], got[1], ra, dec) < 0.1


@pytest.mark.parametrize("when,lat,body,az,alt", TOPOCENTRIC)
def test_altitude_and_azimuth(when, lat, body, az, alt):
    t = epoch(when)
    got = S.moon_altaz(lat, 0.0, t) if body == "Moon" else S.altaz(*S.planet_position(body, t), lat, 0.0, t)
    assert got[0] == pytest.approx(alt, abs=0.2)
    assert abs((got[1] - az + 180) % 360 - 180) * math.cos(math.radians(alt)) < 0.25


@pytest.mark.parametrize("day,lat,name,rise,tr,sets,top", RTS)
def test_rise_transit_set(day, lat, name, rise, tr, sets, top):
    t0 = epoch(day)

    def position(t):
        return S.planet_position(name, t)

    def above(t):
        return S.altaz(*position(t), lat, 0.0, t)[0] - S.PLANET_HORIZON

    got = S.transit(position, 0.0, t0, t0 + 86400)
    assert abs(got - epoch(f"{day} {tr}")) <= 120
    assert S.altaz(*position(got), lat, 0.0, got)[0] == pytest.approx(top, abs=0.2)
    spans = S.windows(above, t0, t0 + 86400)
    assert any(abs(a - epoch(f"{day} {rise}")) <= 150 for a, _ in spans)
    assert any(abs(b - epoch(f"{day} {sets}")) <= 150 for _, b in spans)


# time, Jupiter (RA, Dec, angular diameter in arc seconds), the four moons' RA, Dec (J2000, degrees)
JUPITER = [
    ("2027-02-10 22:00", (144.39122, 15.27927, 45.20515),
     ((144.38113, 15.28274), (144.34086, 15.29828), (144.47992, 15.24635), (144.53398, 15.22625))),
    ("2027-02-13 01:00", (144.11577, 15.37349, 45.19582),
     ((144.14551, 15.36235), (144.17248, 15.35283), (144.07003, 15.39097), (144.26900, 15.31815))),
    ("2026-03-20 20:00", (106.18333, 22.96747, 40.28936),
     ((106.21472, 22.96395), (106.13391, 22.97338), (106.10390, 22.97629), (106.04178, 22.98338))),
    ("2031-08-15 12:00", (257.73609, -22.66022, 41.71028),
     ((257.76547, -22.66143), (257.74309, -22.66263), (257.79331, -22.66739), (257.72209, -22.65338))),
]


@pytest.mark.parametrize("when,jup,moons", JUPITER)
def test_jupiter_moons(when, jup, moons):
    ra, dec, diameter = jup
    radius = diameter / 2 / 3600
    for (name, x, _), (mra, mdec) in zip(S.jupiter_moons(epoch(when)), moons):
        east = (mra - ra) * math.cos(math.radians(dec))
        along = math.copysign(math.hypot(east, mdec - dec), east) / radius     # the moons lie on a line
        assert x == pytest.approx(-along, abs=0.6), name                       # x is west positive


def test_windows_and_intersections():
    f = lambda t: math.sin(t / 1000)                                           # noqa: E731
    spans = S.windows(f, 100, 10000, 300)
    assert spans[0][0] == 100 and abs(spans[0][1] - 1000 * math.pi) < 1
    assert S.intersect([(0, 10), (20, 30)], [(5, 25)]) == [(5, 10), (20, 25)]
    assert S.total([(0, 10), (20, 25)]) == 15
    assert S.windows(lambda t: 1.0, 0, 100) == [(0, 100)] and S.windows(lambda t: -1.0, 0, 100) == []


# the Sun's airless elevation, topocentric (Horizons quantity 4): what the twilight times rest on
@pytest.mark.parametrize("when,lat,alt", [("2027-02-10 22:00", 0, -53.898963), ("2027-02-10 20:00", 45, -28.625399),
                                          ("2026-03-20 03:00", -45, -30.918990), ("2026-12-21 18:00", 80, -23.141282)])
def test_sun_altitude(when, lat, alt):
    t = epoch(when)
    assert astro.sun_altitude(lat, 0.0, astro.sun_point(t)) == pytest.approx(alt, abs=0.02)   # 0.02: a few seconds
