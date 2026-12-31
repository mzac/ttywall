"""Day or night for the weather symbols of the header and the pixel boxes (#922). Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.test_layout import T0  # noqa: E402
from ttywall.core.state import Snapshot, Store  # noqa: E402
from ttywall.plugins import _tempest_api as ta  # noqa: E402
from ttywall.plugins import _weather as wx  # noqa: E402
from ttywall.render import wxwidgets as WX  # noqa: E402
from ttywall.render.gfx import weatherdata as WD  # noqa: E402

CLEAR = {"condition_code": "clear", "temperature": 12.0, "temp_unit": "C"}
NOON = 1_750_507_200.0                                  # 2025-06-21 12:00 UTC
NIGHT = NOON + 12 * 3600
PLACE = {"latitude": 50.0, "longitude": 0.0}


def icon(facts, fc=None, t=NOON, **o):
    return WD.common(facts, fc, t, o)["icon"]


@pytest.mark.parametrize("code,day,night", [("clear", "sun", "moon"), ("partly_cloudy", "partly", "partly_night"),
                                            ("rain", "rain", "rain")])
def test_header_day_night_unknown(code, day, night):
    f = {**CLEAR, "condition_code": code}
    assert icon({**f, "is_day": True}) == day
    assert icon({**f, "is_day": False}) == night
    assert icon(f) == day                               # unknown: as before


def test_header_source_of_the_condition_then_the_page_sun():
    assert icon(CLEAR, t=NOON, **PLACE) == "sun"
    assert icon(CLEAR, t=NIGHT, **PLACE) == "moon"
    assert icon({**CLEAR, "is_day": True}, t=NIGHT, **PLACE) == "sun"       # the source's word wins
    # the condition comes from the forecast source: its answer, not the page source's
    assert icon({"is_day": True}, {**CLEAR, "is_day": False}) == "moon"
    assert icon({"is_day": False}, CLEAR, t=NOON, **PLACE) == "sun"
    assert icon({"sunrise_ts": NOON - 6 * 3600, "sunset_ts": NOON + 6 * 3600}, CLEAR, t=NIGHT) == "moon"
    # the pro style shares it
    assert WD.pro_data({**CLEAR, "is_day": False}, None, NOON, {})["icon"] == "moon"


def test_header_polar_day_and_night():
    place = {"latitude": 80.0, "longitude": 0.0}
    assert icon(CLEAR, t=NIGHT, **place) == "sun"                           # June: the midnight sun
    assert icon(CLEAR, t=NOON + 183 * 86400, **place) == "moon"


def test_daylight_of_an_hour():
    sun = {"sunrise_ts": NOON - 6 * 3600, "sunset_ts": NOON + 6 * 3600}
    row = lambda s: {"time": s}                                             # noqa: E731
    assert wx.daylight_hour(sun, row("2025-06-21T13:00"), "UTC") is True
    assert wx.daylight_hour(sun, row("2025-06-21T23:00"), "UTC") is False
    assert wx.daylight_hour(sun, row("2025-06-22T13:00"), "UTC") is True    # tomorrow, from today's sun times
    assert wx.daylight_hour(sun, row("2025-06-22T03:00+00:00"), "UTC") is False
    assert wx.daylight_hour(sun, {**row("2025-06-21T13:00"), "is_day": False}, "UTC") is False
    assert wx.daylight_hour({}, row("2025-06-21T13:00"), "UTC") is None
    assert wx.daylight_hour(sun, row("soon"), "UTC") is None
    assert wx.daylight_hour(sun, row("2025-07-21T13:00"), "UTC") is None    # far from the sun times


def _values(kind, facts, opts=None):
    s = Store(clock=FakeClock(T0))
    s.register_source("wx", 60, widgets={})
    s.publish("wx", Snapshot(facts=facts))
    s.tick()
    return WX.WxBox(kind, {"source": "wx", **(opts or {})}).values(s.view("wx"))


def test_today_box():
    assert _values("today", {**CLEAR, "is_day": False})["icon"] == "moon"
    assert _values("today", {**CLEAR, "is_day": True})["icon"] == "sun"
    assert _values("today", CLEAR)["icon"] == "sun"


def test_forecast_strip_hours_have_their_own_night_and_days_do_not():
    hourly = [{"time": "2026-12-21T12:00", "code": 0, "is_day": True}, {"time": "2026-12-21T23:00", "code": 2, "is_day": False},
              {"time": "2026-12-22T00:00", "code": 0}]
    daily = [{"date": "2026-12-21", "code": 0}]
    facts = {**CLEAR, "is_day": False, "hourly": hourly, "daily": daily}
    d = _values("forecast_strip", facts, {"mode": "hourly", "step": 1})
    assert [c[1] for c in d["cols"]] == ["sun", "partly_night", "sun"]      # the last hour says nothing
    assert [c[1] for c in _values("forecast_strip", facts)["cols"]] == ["sun"]


def test_tempest_hours_carry_day_or_night():
    hours = [{"time": NOON + 3600 * i, "icon": s} for i, s in enumerate(("clear-day", "clear-night", "cloudy"))]
    out = ta.forecast_facts({"forecast": {"hourly": hours, "daily": []}}, float)
    assert [r.get("is_day") for r in out["hourly"]] == [True, False, None]
