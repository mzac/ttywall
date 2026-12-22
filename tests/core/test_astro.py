"""core/astro.py against the U.S. Naval Observatory (public domain): https://aa.usno.navy.mil/data/ , typed from its
"moon/phases/year" and "rstt/oneday" services (all times UT). The places are documentation points on the Greenwich
meridian: 45 N, 0 N, 45 S, 65 N, 80 N, 80 S."""
from datetime import date, datetime, timezone

import pytest

from ttywall.core import astro as A

# principal phases, five of each of five years
PHASES = [
    ("2019-01-14 06:45", "first_quarter"), ("2019-03-21 01:43", "full"), ("2019-05-26 16:34", "last_quarter"),
    ("2019-08-01 03:12", "new"), ("2019-10-05 16:47", "first_quarter"), ("2024-01-11 11:57", "new"),
    ("2024-03-17 04:11", "first_quarter"), ("2024-05-23 13:53", "full"), ("2024-07-28 02:51", "last_quarter"),
    ("2024-10-02 18:49", "new"), ("2026-01-10 15:48", "last_quarter"), ("2026-03-19 01:23", "new"),
    ("2026-05-23 11:11", "first_quarter"), ("2026-07-29 14:36", "full"), ("2026-10-03 13:25", "last_quarter"),
    ("2027-01-15 20:34", "first_quarter"), ("2027-03-22 10:44", "full"), ("2027-05-28 13:58", "last_quarter"),
    ("2027-08-02 10:05", "new"), ("2027-10-07 11:47", "first_quarter"), ("2031-01-16 12:47", "last_quarter"),
    ("2031-03-23 03:49", "new"), ("2031-05-29 11:19", "first_quarter"), ("2031-08-03 01:45", "full"),
    ("2031-10-08 10:50", "last_quarter"),
]

# date, latitude, lit % at 12:00 UT, (civil dawn, sunrise, upper transit, sunset, civil dusk), (moonrise, moonset)
DAYS = [
    ("2019-01-21", 45, 100, ("06:59", "07:31", "12:11", "16:52", "17:24"), ("17:22", "07:43")),
    ("2024-11-15", 0, 100, ("05:19", "05:41", "11:45", "17:48", "18:10"), ("17:32", "05:01")),
    ("2026-03-20", 0, 3, ("05:44", "06:04", "12:07", "18:11", "18:31"), ("07:03", "19:27")),
    ("2026-03-20", 45, 3, ("05:34", "06:03", "12:07", "18:12", "18:42"), ("06:26", "20:20")),
    ("2026-03-20", 80, 3, ("03:45", "05:52", "12:07", "18:28", "20:38"), ("03:23", None)),
    ("2026-05-01", 65, 100, ("02:12", "03:26", "11:57", "20:31", "21:47"), ("21:30", "02:42")),
    ("2026-06-05", -80, 78, (None, None, None, None, None), (None, None)),
    ("2026-06-21", -45, 46, ("07:05", "07:39", "12:02", "16:25", "16:59"), ("11:41", None)),
    ("2026-06-21", 45, 46, ("03:36", "04:13", "12:02", "19:50", "20:28"), ("11:40", "23:49")),
    ("2026-06-21", 80, 46, (None, None, "12:02", None, None), ("11:40", "00:26")),
    ("2026-12-21", -45, 90, ("03:32", "04:09", "11:58", "19:47", "20:24"), ("17:21", "01:18")),
    ("2026-12-21", 45, 90, ("07:01", "07:35", "11:58", "16:21", "16:55"), ("13:39", "04:38")),
    ("2026-12-21", 80, 90, (None, None, None, None, None), (None, None)),
    ("2027-04-12", -45, 34, ("06:01", "06:31", "12:01", "17:30", "18:00"), ("12:58", "21:15")),
    ("2027-07-04", 0, 0, ("05:38", "06:01", "12:04", "18:08", "18:31"), ("06:14", "18:45")),
    ("2027-09-10", 45, 75, ("05:03", "05:32", "11:57", "18:21", "18:51"), ("15:54", None)),
    ("2027-10-05", 80, 31, ("05:16", "07:18", "11:48", "16:15", "18:16"), (None, None)),
    ("2031-08-15", -45, 7, ("06:27", "06:58", "12:05", "17:12", "17:42"), ("05:04", "14:55")),
]


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("when,name", PHASES)
def test_phase_instants(when, name):
    t = epoch(when)
    (got, at), = A.moon_events(t - 2 * 86400, 1)
    assert got == name and abs(at - t) < 600
    lit, waxing, label = A.moon_phase(t)
    assert label == A.MOON_NAMES[A.PHASE_EVENTS.index(name) * 2]
    assert lit == pytest.approx({"new": 0.0, "first_quarter": 0.5, "full": 1.0, "last_quarter": 0.5}[name], abs=0.01)
    if name == "first_quarter":
        assert waxing
    elif name == "last_quarter":
        assert not waxing


@pytest.mark.parametrize("day,lat,lit,sun,moon", DAYS)
def test_illumination_and_rise_set(day, lat, lit, sun, moon):
    mid = epoch(day + " 00:00")
    assert A.moon_phase(mid + 43200)[0] * 100 == pytest.approx(lit, abs=1)
    st = A.sun_times(lat, 0.0, date.fromisoformat(day), "UTC")
    got = (st.first_light, st.sunrise, st.noon, st.sunset, st.last_light)
    for ours, ref in zip(got, sun):
        if ref is None:
            if ours != st.noon:                   # the USNO gives no transit of a sun that stays below the horizon
                assert ours is None
        else:
            assert abs(ours - epoch(f"{day} {ref}")) <= 120
    for ours, ref in zip(A.moon_times(lat, 0.0, mid), moon):
        # at 80 N on 2026-06-21 the moon sets twice; the first is reported, as here
        assert (ours is None) == (ref is None)
        if ref is not None:
            assert abs(ours - epoch(f"{day} {ref}")) <= 120


def test_polar_day_and_night():
    day = A.sun_times(80.0, 0.0, date(2026, 6, 21), "UTC")
    assert (day.first_light, day.sunrise, day.sunset, day.last_light) == (None,) * 4 and day.day_length == 86400
    night = A.sun_times(80.0, 0.0, date(2026, 12, 21), "UTC")
    assert (night.sunrise, night.sunset) == (None, None) and night.day_length == 0
    # no astronomical darkness at 55 N at midsummer
    assert A.sun_crossings(55.0, 0.0, date(2026, 6, 21), "UTC", A.ASTRONOMICAL_ALT) == (None, None)


@pytest.mark.parametrize("tz,lon", [("Pacific/Kiritimati", -157.4), ("Pacific/Pago_Pago", -170.7), ("UTC", 179.9),
                                    ("Europe/Amsterdam", 0.0)])
def test_the_events_belong_to_the_civil_day(tz, lon):
    from zoneinfo import ZoneInfo

    for day in (date(2026, 3, 29), date(2026, 10, 25)):
        st = A.sun_times(2.0, lon, day, tz)
        assert st.sunrise < st.noon < st.sunset
        noon = datetime.fromtimestamp(st.noon, ZoneInfo(tz))
        if tz != "UTC":
            assert noon.date() == day
        assert st.day_length == pytest.approx(12.1 * 3600, abs=600)


def test_age_and_events():
    events = A.moon_events(epoch("2026-01-01 00:00"), 8)
    assert [n for n, _ in events] == ["full", "last_quarter", "new", "first_quarter"] * 2
    assert all(a < b for (_, a), (_, b) in zip(events, events[1:]))
    new = events[2][1]
    assert A.moon_age(new + 3 * 86400) == pytest.approx(3, abs=0.01)
    assert 29 < A.moon_age(new - 3600) < 30
    assert A.moon_events(new, 1)[0][0] == "first_quarter"


def test_events_never_repeat():
    """The start of the search may fall on an event or a moment before it, over some 30 years."""
    for i in range(400):
        t = 9e8 + i * 2.5e6
        events = A.moon_events(t, 4)
        for _, at in events[:1]:
            for off in (-1.5, -0.5, 0, 0.5, 1.5):
                events += A.moon_events(at + off, 4)
                s = A.spring_neap(at + off)
                assert 0 < s.to_springs < 16.5 and 0 < s.to_neaps < 16.5 and s.state != "between"
        for k in range(0, len(events), 4):
            four = events[k:k + 4]
            assert all(6 * 86400 < b - a < 9 * 86400 for (_, a), (_, b) in zip(four, four[1:]))
            assert {n for n, _ in four} == set(A.PHASE_EVENTS)


def test_spring_neap():
    full, quarter = epoch("2026-01-03 10:03"), epoch("2026-01-10 15:48")        # USNO, as above
    s = A.spring_neap(full - 3600)
    assert s.state == "springs" and s.to_springs == pytest.approx(1 / 24, abs=0.01)
    assert s.to_neaps == pytest.approx((quarter - full + 3600) / 86400, abs=0.01)
    assert A.spring_neap(full + 86400).state == "springs"
    mid = A.spring_neap(full + 3.5 * 86400)
    assert mid.state == "between" and 10 < mid.to_springs < 13 and 3 < mid.to_neaps < 5
    assert A.spring_neap(quarter - 86400).state == "neaps"


def test_stdlib_only():
    import pathlib
    import re

    names = re.findall(r"^(?:from|import) (\w+)", pathlib.Path(A.__file__).read_text(), re.M)
    assert set(names) <= {"__future__", "math", "datetime", "typing", "zoneinfo"}
