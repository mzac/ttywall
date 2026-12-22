"""Positions as "lat,lon" or a Maidenhead grid square (synthetic squares only)."""

from __future__ import annotations

import pytest

from ttywall.plugins._common import (LocationError, distance_bearing, locator_distance_bearing, locator_to_position,
                                     parse_location, parse_position, position_to_locator)


@pytest.mark.parametrize("locator, centre", [
    ("JJ00", (0.5, 1.0)),
    ("JJ00aa", (1 / 48, 1 / 24)),
    ("JJ00aa00", (1 / 480, 1 / 240)),
    ("AA00aa", (-90 + 1 / 48, -180 + 1 / 24)),
    ("RR99xx", (90 - 1 / 48, 180 - 1 / 24)),
    ("RR99xx99", (90 - 1 / 480, 180 - 1 / 240)),
    ("JJ11bb23", (1 + 1 / 24 + 3.5 / 240, 2 + 2 / 24 + 2.5 / 120)),
])
def test_known_squares_and_centres(locator, centre):
    for text in (locator, locator.lower(), locator.upper(), f"  {locator} \n"):
        assert parse_location(text) == pytest.approx(centre, abs=1e-9)
    assert position_to_locator(*centre, len(locator)) == locator


def test_position_to_locator_edges():
    assert position_to_locator(0, 0) == "JJ00aa"
    assert position_to_locator(-90, -180, 8) == "AA00aa00"
    assert position_to_locator(90, 180, 8) == "RR99xx99"
    assert position_to_locator(1.5, -2.25, 4) == "IJ81"
    for i in range(4320):  # every south-west corner on a 6 character edge stays in its own square
        lat, lon = i / 24 - 90, i / 12 - 180
        south, west = locator_to_position(position_to_locator(lat, lon))
        assert (south - 1 / 48, west - 1 / 24) == pytest.approx((lat, lon), abs=1e-6)
    for bad in ((91, 0), (0, 181), (float("nan"), 0)):
        with pytest.raises(ValueError):
            position_to_locator(*bad)
    with pytest.raises(ValueError):
        position_to_locator(0, 0, 5)


@pytest.mark.parametrize("bad", [
    "", "JJ", "JJ0", "JJ00a", "JJ00aa0", "JJ00aa00aa", "SJ00", "JS00", "ZZ00aa", "JJ00ya", "JJ00az", "JJaa", "J000",
    "JJ00 aa", "JJ00aa,", "JJ00aa,430", "JJ00aa,1.0", "JJ\u0660\u0660", "somewhere", "91,0", "0,181", "nan,0", "1,2,3",
])
def test_bad_values_are_never_quoted(bad):
    with pytest.raises(LocationError) as e:
        parse_location(bad)
    assert len(bad) < 3 or bad not in str(e.value)


def test_lat_lon_still_works_and_altitude():
    assert parse_position(" 10.5 , -20 ") == (10.5, -20.0, None)
    assert parse_position("10.5,-20,250", altitude=True) == (10.5, -20.0, 250.0)
    assert parse_position("JJ00aa , 430", altitude=True) == pytest.approx((1 / 48, 1 / 24, 430.0))
    for bad in ("JJ00aa,x", "JJ00aa,nan", "JJ00aa,1,2", "JJ00aa,"):
        with pytest.raises(LocationError):
            parse_position(bad, altitude=True)


def test_min_chars():
    with pytest.raises(LocationError, match="6 or more") as e:
        parse_location("JJ00", min_chars=6)
    assert "JJ00" not in str(e.value)
    assert parse_location("JJ00aa", min_chars=6)
    assert parse_location("0.5,1", min_chars=6) == (0.5, 1.0)


def test_distance_and_bearing():
    km, deg = distance_bearing(0, 0, 0, 1)
    assert km == pytest.approx(111.19, abs=0.01) and deg == pytest.approx(90)
    km, deg = locator_distance_bearing("JJ00aa", "JJ01aa")  # one degree north
    assert km == pytest.approx(111.19, abs=0.01) and deg == pytest.approx(0, abs=1e-6)
    assert locator_distance_bearing("JJ01aa", "JJ00aa")[1] == pytest.approx(180)
    assert locator_distance_bearing("JJ00aa", "jj00AA") == (0.0, 0.0)
