"""adsb geometry, range hysteresis, formatting and fact decoding (pure functions, no server)."""

from __future__ import annotations

import math

import pytest

from ttywall.plugins import _adsb as A
from ttywall.plugins.adsb import clean


def test_offset_km_known_points():
    assert A.offset_km(0, 0, 0, 0) == (0.0, 0.0)
    e, n = A.offset_km(0, 0, 0, 1)  # one degree of longitude on the equator
    assert (e, n) == pytest.approx((111.195, 0.0), abs=0.01)
    e, n = A.offset_km(0, 0, 1, 0)
    assert (e, n) == pytest.approx((0.0, 111.195), abs=0.01)
    e, n = A.offset_km(0, 0, -1, -1)
    assert e < 0 and n < 0 and math.hypot(e, n) == pytest.approx(157.2, abs=0.2)
    # away from the equator a degree of longitude is shorter
    e, n = A.offset_km(60, 10, 60, 11)
    assert e == pytest.approx(111.195 * 0.5, rel=0.01)
    # symmetric round trip and the antimeridian
    e, n = A.offset_km(10, 179.5, 10, -179.5)
    assert e > 0 and e == pytest.approx(111.195 * math.cos(math.radians(10)), rel=0.01)


@pytest.mark.parametrize("d,b", [(10, 0), (10, 45), (10, 90), (10, 135), (10, 180), (10, 225), (10, 270), (10, 315), (250, 33)])
def test_polar_and_back(d, b):
    e, n = A.polar_km(d, b)
    assert A.distance_km(e, n) == pytest.approx(d) and A.bearing_deg(e, n) == pytest.approx(b)


def test_bearing_range_and_origin():
    assert A.bearing_deg(0, 0) == 0.0
    assert A.bearing_deg(-1, 0) == 270.0 and A.bearing_deg(0, -1) == 180.0 and 0 <= A.bearing_deg(-1e-9, 5) < 360


def test_auto_range_picks_the_step_that_holds_the_95th_percentile():
    r = A.AutoRange([10, 20, 50, 100], hold=60)
    assert r.wanted([]) is None
    assert r.wanted([3, 4, 5]) == 10
    assert r.wanted([3] * 19 + [60]) == 10  # the one far plane is the top 5%
    assert r.wanted([3] * 18 + [60, 60]) == 100
    assert r.wanted([500]) == 100  # beyond the last step: the last step


def test_auto_range_hysteresis():
    r = A.AutoRange([10, 20, 50, 100], hold=60)
    assert r.update(0, [5, 6]) == 10  # the first answer is immediate
    assert r.update(1, [30]) == 10 and r.update(30, [30]) == 10 and r.update(60, [30]) == 10  # wants 50 for 59 s
    assert r.update(61, [30]) == 50  # held for 60 s
    # a wish that comes and goes never changes it
    for t in range(62, 400, 20):
        want = [5] if (t // 20) % 2 else [90]
        assert r.update(t, want) == 50
    # the wish must be for the same step the whole time
    assert r.update(500, [90]) == 50 and r.update(530, [15]) == 50 and r.update(560, [15]) == 50
    assert r.update(591, [15]) == 20
    assert r.update(1000, []) == 20  # an empty sky changes nothing


def test_auto_range_zooms_in_only_with_a_margin():
    r = A.AutoRange([10, 20, 50, 100], hold=0)
    assert r.update(0, [60]) == 100
    assert r.update(1, [49]) == 100 and r.update(2, [49]) == 100  # 49 of 50 is too close to the edge
    r.update(3, [42])
    assert r.update(4, [42]) == 50  # within 85%: zooms in (after the hold)
    assert r.update(5, [49]) == 50 and r.update(6, [49]) == 50  # and stays while it fits
    r.update(7, [51])
    assert r.update(8, [51]) == 100  # zooming out needs no margin
    assert A.AutoRange(A.RANGE_STEPS).update(0, []) == 100  # an empty sky starts at 100 (nm or km)


def test_range_steps_follow_the_unit():
    assert A.range_steps_km("aviation")[5] == pytest.approx(185.2) and A.range_steps_km("metric")[5] == 100


def test_formatting():
    assert [A.fmt_alt(x, "aviation") for x in (A.ALT_GROUND, A.ALT_UNKNOWN, 4500, 17999, 18000, 36000)] == \
        ["GND", "-", "4500", "17999", "FL180", "FL360"]
    assert A.fmt_alt(36000, "metric") == "10973"
    assert A.fmt_alt(36000, "aviation", transition_ft=6000) == "FL360"
    assert (A.fmt_speed(450, "aviation"), A.fmt_speed(450, "metric"), A.fmt_speed(-1, "aviation")) == ("450", "833", "-")
    assert (A.fmt_dist(18.52, "aviation"), A.fmt_dist(185.2, "aviation"), A.fmt_dist(18.52, "metric")) == ("10.0", "100", "18.5")
    assert (A.climb_mark(0), A.climb_mark(900), A.climb_mark(-900), A.climb_mark(100)) == ("-", "^", "v", "-")


def ac(**kw):
    d = dict(index=0, hex="a00001", flight="TST1", type="B738", reg="", e=3.0, n=4.0, alt=36000, gs=450.0, track=90.0,
             vs=0.0, squawk=1200, age=0.0, flags=0, rssi=-10.0)
    d.update(kw)
    return A.Aircraft(**d)


def test_label_data_and_properties():
    assert A.label_data(ac(), "aviation") == "360-45"
    assert A.label_data(ac(vs=900, alt=8200, gs=240), "aviation") == "082^24"
    assert A.label_data(ac(vs=-900, alt=A.ALT_GROUND, gs=0), "aviation") == "GNDv00"
    assert A.label_data(ac(alt=A.ALT_UNKNOWN, gs=-1), "aviation") == "---" + "-" + "--"
    assert A.label_data(ac(), "metric") == "110-83"
    a = ac()
    assert (a.dist_km, a.callsign, a.has_pos, a.ground, a.emergency, a.stale) == (5.0, "TST1", True, False, False, False)
    assert ac(flight="").callsign == "a00001" and ac(flags=A.F_NOPOS).has_pos is False
    assert A.aircraft_fg(ac(flags=A.F_EMERG)) == 1 and A.aircraft_fg(ac(flags=A.F_STALE)) == 8


def test_decode_tolerates_broken_facts():
    assert A.decode({}) == [] and A.decode({"tracks": "x"}) == [] and A.decode({"tracks": [1, 2, 3]}) == []
    one = A.decode({"tracks": list(range(10)) + list(range(10)), "names": "a00001 TST1 - -"})
    assert len(one) == 2 and one[0].flight == "TST1" and one[0].type == "" and one[1].hex == ""  # no names for the 2nd
    assert A.trails_of({"trails": [0, 1, 2, 0, 3, 4, 1, 5, 6, 7]}) == {0: [(1.0, 2.0), (3.0, 4.0)], 1: [(5.0, 6.0)]}


def test_sort_and_filters():
    acs = [ac(index=0, hex="a1", flight="ZED", e=30, n=0, alt=1000, gs=100), ac(index=1, hex="a2", flight="ABC", e=10, n=0, alt=30000, gs=400),
           ac(index=2, hex="a3", flight="", e=0, n=0, alt=A.ALT_UNKNOWN, gs=-1, flags=A.F_NOPOS)]
    order = lambda how: [a.hex for a in A.sort_aircraft(acs, how)]  # noqa: E731
    assert order("distance") == ["a2", "a1", "a3"] and order("altitude") == ["a2", "a1", "a3"]
    assert order("callsign") == ["a3", "a2", "a1"]  # no flight: the hex stands in ("a3" < "abc" < "zed")
    assert order("speed") == ["a2", "a1", "a3"]


def test_clean_text():
    assert clean(" ab\x1b[1mc d\u202e", 8) == "ab[1mcd" and clean(5, 3) == "" and clean("x" * 99, 4) == "xxxx"
