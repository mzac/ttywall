"""The pixel weather widgets (#564): text versions at every size, goldens at 40x8 and 192x54, the pictures, motion, stale
data and the page integration (synthetic data)."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden
from ttywall.core.pageoptions import check_pages
from ttywall.core.state import Snapshot, Store
from ttywall.core.wxkinds import WX_KINDS
from ttywall.plugins.base import PixelEnv
from ttywall.render import weatherwidgets as WW
from ttywall.render import wxwidgets as WX
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

FACTS = {"wind": 14.2, "wind_gust": 19.1, "wind_lull": 9.0, "wind_dir": 225.0, "wind_unit": "km/h",
         "wind_dir_hist": [0, 0, 0, 0, 0, 3, 5, 1], "pressure": 1013.2, "pressure_unit": "hPa", "pressure_trend": -4.1,
         "rain_today": 12.4, "rain_rate": 9.8, "rain_unit": "mm", "rain_history": [0, 0, 0.2, 1, 3, 5, 2, 0, 0, 0.5] * 2,
         "temperature": 21.4, "feels_like": 23.0, "temp_high": 27.0, "temp_low": 14.0, "dew_point": 12.0, "temp_unit": "C",
         "humidity": 58, "uv": 7.2, "solar": 812,
         # set 2 (#565)
         "wind_dir_hist16": [0, 0, 1, 2, 6, 14, 22, 15, 8, 3, 1, 0, 0, 0, 0, 0],
         "wind_dir_bands": [[0, 0, 0, 0]] * 3 + [[1, 1, 0, 0], [3, 3, 0, 0], [6, 6, 2, 0], [8, 10, 3, 1], [5, 7, 3, 0],
                                                   [3, 4, 1, 0], [1, 2, 0, 0], [1, 0, 0, 0]] + [[0, 0, 0, 0]] * 5,
         "wind_dir_history": [200 + (i * 7) % 40 for i in range(30)], "wind_history": [8 + (i * 5) % 12 for i in range(30)],
         "history_hours": 6, "lightning_count": 14, "lightning_3h": 31, "lightning_dist": 8, "lightning_age": 3,
         "lightning_bands": [1, 6, 14, 8, 2], "lightning_band_edges": [5, 10, 20, 40], "dist_unit": "km",
         "sunrise_ts": int(T0) - 6 * 3600, "sunset_ts": int(T0) + 7 * 3600, "day_length_change": 2,
         "aqi": 34, "aqi_scale": "eu", "pm2_5": 9.4, "pm10": 18.2, "ozone": 71, "no2": 12.5, "so2": 3.1,
         "pollen_tree": 16, "pollen_grass": 55,
         "illuminance": 48000, "cloud_cover": 40, "visibility": 12, "condition_code": "rain", "condition": "Rain",
         "daily": [{"date": f"2026-12-{21 + i}", "high": 24 - i, "low": 13 - i, "pop": [10, 40, 80, 60, 20][i],
                    "code": [0, 2, 61, 95, 3][i]} for i in range(5)]}
OPT = {"source": "wx"}
ENV = PixelEnv(source="wx", fg=(234, 237, 243), bg=(10, 13, 19), accent=(0, 200, 200))


def mk(clock=None, **over) -> Store:
    s = Store(clock=clock or FakeClock(T0))
    s.register_source("wx", 60, widgets={})
    s.publish("wx", Snapshot(facts={**FACTS, **over}))
    s.tick()
    return s


def text(kind, store, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    WX.WxBox(kind, OPT).render(store.view("wx"), Canvas(g, glyphs=profile.glyphs), profile)
    return g, "\n".join(g.text_lines())


@pytest.mark.parametrize("kind", WX_KINDS)
@pytest.mark.parametrize("w,h", [(40, 6), (38, 5), (60, 12), (120, 24)])
@pytest.mark.parametrize("profile", [LINUX, LINUX_BLOCKS, XTERM], ids=lambda p: p.name)
def test_text_fits_every_size(kind, w, h, profile):
    _, out = text(kind, mk(), w, h, profile)
    lines = out.split("\n")
    assert len(lines) == h and all(len(ln) == w for ln in lines)


@pytest.mark.parametrize("kind", WX_KINDS)
@pytest.mark.parametrize("w,h", [(1, 1), (5, 2), (12, 3)])
def test_tiny_boxes_and_empty_source(kind, w, h):
    text(kind, mk(), w, h)
    s = Store(clock=FakeClock(T0))
    s.register_source("wx", 60, widgets={})
    text(kind, s, w, h)


# the number and the word survive in a 40x8 box
KEEP = {"wind_compass": ("14", "SW"), "thermometer": ("21.4",), "wind_sock": ("14 km/h", "SW"), "barometer": ("1013.2", "falling"),
        "humidity": ("58", "dew"), "rain_gauge": ("12.4", "HEAVY"), "uv_meter": ("UV 7", "HIGH"), "anemometer": ("Bft 3", "Gentle"),
        "wind_rose": ("SE", "samples"), "wind_trace": ("SW", "now"), "lightning": ("14 strikes", "last 8 km"),
        "sun_arc": ("rise", "set"), "forecast_strip": ("Mon", "24/13"),
        "light_gauge": ("Daylight", "lux"), "sky_strip": ("Scattered", "visibility"), "precip": ("Rain", "mm/h"), "today": ("Today", "high 27"),
        "comfort": ("Comfortable", "dew 12"), "air_quality": ("AQI 34", "PM2.5")}


@pytest.mark.parametrize("kind", WX_KINDS)
def test_small_text_keeps_number_and_word(kind):
    _, out = text(kind, mk(), 38, 6)
    for part in KEEP[kind]:
        assert part in out, (kind, out)


@pytest.mark.parametrize("kind", WX_KINDS)
@pytest.mark.parametrize("size", [(40, 8), (192, 54)])
def test_golden(kind, size):
    parts = [text(kind, mk(), *size, p)[0] for p in (LINUX_BLOCKS, XTERM)]
    check_golden(f"wx_{kind}_{size[0]}x{size[1]}", parts[0])
    check_golden(f"wx_{kind}_{size[0]}x{size[1]}_xterm", parts[1])


@pytest.mark.parametrize("kind", WX_KINDS)
def test_stale_values_blank(kind):
    clock = FakeClock(T0)
    s = mk(clock)
    clock.advance(3600)
    s.tick()
    _, out = text(kind, s, 40, 8)
    assert "---" in out or kind in ("wind_compass",)
    assert "14.2" not in out and "1013" not in out and "21.4" not in out


@pytest.mark.parametrize("kind", WX_KINDS)
@pytest.mark.parametrize("size", [(640, 600), (480, 300), (100, 60), (40, 20)])
def test_pictures_have_the_box_size(kind, size):
    s = mk()
    img = WX.WxBox(kind, OPT).render_pixels(s.view("wx"), ENV, *size, 1.0)
    assert img.size == size and img.mode == "RGB"
    empty = Store(clock=FakeClock(T0))
    empty.register_source("wx", 60, widgets={})
    assert WX.WxBox(kind, OPT).render_pixels(empty.view("wx"), ENV, *size, 1.0).size == size


def test_pixels_off_is_text():
    s = mk()
    assert WX.WxBox("thermometer", {**OPT, "pixels": "off"}).pixel_state(s.view("wx"), ENV, 0.0) is None
    assert WX.WxBox("thermometer", OPT).pixel_state(s.view("wx"), ENV, 0.0) is not None


def test_token_follows_the_values_and_colours():
    box = WX.WxBox("thermometer", OPT)
    a = box.pixel_state(mk().view("wx"), ENV, 0.0)
    assert a == box.pixel_state(mk().view("wx"), ENV, 5.0)
    assert a != box.pixel_state(mk(temperature=5.0).view("wx"), ENV, 0.0)


def test_motion():
    s = mk()
    v = s.view("wx")
    assert WX.WxBox("wind_sock", OPT).pixel_motion(v, ENV, 0.0) == 6.0
    assert WX.WxBox("anemometer", OPT).pixel_motion(v, ENV, 0.0) == 8.0
    assert WX.WxBox("rain_gauge", OPT).pixel_motion(v, ENV, 0.0) == 4.0
    assert WX.WxBox("thermometer", OPT).pixel_motion(v, ENV, 0.0) == 0.0
    calm = mk(wind=0.0, wind_gust=0.0, wind_lull=0.0, rain_rate=0.0).view("wx")
    for k in ("wind_sock", "anemometer", "rain_gauge"):
        assert WX.WxBox(k, OPT).pixel_motion(calm, ENV, 0.0) == 0.0


def test_anemometer_phase_never_jumps_and_steps_are_capped():
    box = WX.WxBox("anemometer", OPT)
    WX._phases.clear()
    slow = box.values(mk(wind=10.0).view("wx"))
    fast = box.values(mk(wind=60.0).view("wx"))
    ph = [box._phase("a", slow, 0.0)]
    for i in range(1, 20):
        ph.append(box._phase("a", slow if i < 10 else fast, i / 8))
    steps = [(b - a) % 360 for a, b in zip(ph, ph[1:])]
    assert max(steps) <= WX.MAX_STEP + 1e-6 and min(steps) >= 0


def test_sock_droops_and_extends_with_speed():
    kt = lambda v: WX.WxBox("wind_sock", OPT).values(mk(wind=v).view("wx"))["kt"]       # noqa: E731
    assert kt(0.0) == 0 and kt(27.8) == pytest.approx(15.0, abs=0.1)
    a = WX.WxBox("wind_sock", OPT)
    img0 = a.render_pixels(mk(wind=0.0, wind_gust=0.0, wind_lull=0.0).view("wx"), ENV, 480, 300, 0.0)
    img1 = a.render_pixels(mk(wind=30.0).view("wx"), ENV, 480, 300, 0.0)
    assert img0.tobytes() != img1.tobytes()


def test_spread_arc():
    assert WX.spread_arc([0, 0, 0, 0, 0, 3, 5, 1]) == (202.5, 337.5)       # sectors 5-7: SW, W, NW
    assert WX.spread_arc([0, 1, 0, 0, 0, 0, 0, 1]) == (292.5, 67.5)        # across north
    assert WX.spread_arc([0] * 8) is None and WX.spread_arc(None) is None


def test_units_are_the_sources():
    s = mk(wind=8.0, wind_gust=11.0, wind_lull=5.0, wind_unit="m/s", temperature=70.0, temp_unit="F", temp_high=None,
           temp_low=None, feels_like=None, dew_point=None, pressure=29.92, pressure_unit="inHg", pressure_trend=0.03,
           rain_unit="in", rain_today=0.5, rain_rate=0.1)
    _, out = text("wind_sock", s, 40, 8)
    assert "8 m/s" in out
    assert "70" in text("thermometer", s, 40, 8)[1]
    assert "29.92 inHg" in text("barometer", s, 40, 8)[1]
    assert "0.5 in" in text("rain_gauge", s, 40, 8)[1]


def test_thermometer_scale_shifts_only_when_needed():
    d = WX.WxBox("thermometer", OPT).values(mk(temperature=45.0).view("wx"))
    assert (d["lo"], d["hi"]) == (-20.0, 50.0)
    assert (WX.WxBox("thermometer", OPT).values(mk().view("wx"))["lo"]) == -20.0


def _page(kind, extra=None):
    s = mk()
    s.pages = {"p": {"grid": {"cols": 40, "rows": 12},
                     "boxes": [{"widget": kind, "at": [0, 0, 40, 12], "options": {**OPT, **(extra or {})}}]}}
    return s


def _render(s, pixels):
    from ttywall.render.layout import render_page
    from tests.render.test_layout import info

    return render_page(s, "p", 160, 45, LINUX_BLOCKS, 0, info(page_name="p", page_count=1, now=s.clock()),
                       pixels=ENV if pixels else None)


@pytest.mark.parametrize("kind", WX_KINDS)
def test_page_integration(kind):
    s = _page(kind)
    assert check_pages(s.pages, {}, ()) == []
    g = _render(s, True)
    assert len(g.pixel_marks) == 1 and g.pixel_marks[0].token[0] == kind
    m = g.pixel_marks[0]
    assert all(g.get(x, y)[0] == 32 for y in range(m.y, m.y + m.h) for x in range(m.x, m.x + m.w))
    img = m.widget.render_pixels(m.view, m.env, m.w * 10, m.h * 20, 1.0)
    assert img.size == (m.w * 10, m.h * 20)
    assert _render(s, False).pixel_marks == []                      # text displays, the mirror and /view
    assert _render(_page(kind, {"pixels": "off"}), True).pixel_marks == []


def test_unknown_option_is_refused_and_missing_source_says_so():
    assert check_pages(_page("thermometer", {"bogus": 1}).pages, {}, ())
    s = _page("thermometer", {"source": "nope"})
    assert "does not exist" in "\n".join(_render(s, True).text_lines())


HOSTILE = [dict(uv=-0.5, wind=-3, rain_today=-1, rain_rate=-2, humidity=-5, pressure=-10, temperature=-80),
           dict(uv=40, wind=900, wind_gust=2000, rain_today=1e6, rain_rate=1e5, humidity=500, pressure=1e5, pressure_trend=1e4),
           dict(wind_unit=None, temp_unit=None, pressure_unit=None, rain_unit=None),
           dict(uv="x", wind=float("inf"), wind_dir_hist=[1, "a", None, 2, 0, 0, 0, 0], rain_history="abc")]


@pytest.mark.parametrize("kind", WX_KINDS)
@pytest.mark.parametrize("over", HOSTILE)
def test_odd_values_never_break_text_or_picture(kind, over):
    s = mk(**over)
    for w, h in [(40, 8), (3, 2), (192, 54)]:
        text(kind, s, w, h)
    b = WX.WxBox(kind, OPT)
    hash(b.pixel_state(s.view("wx"), ENV, T0))
    assert b.render_pixels(s.view("wx"), ENV, 200, 150, T0).size == (200, 150)


# ---- set 2 (#565) -----------------------------------------------------------------------------------------------


def test_rose_uses_bands_then_the_plain_counts():
    box = WX.WxBox("wind_rose", OPT)
    d = box.values(mk().view("wx"))
    assert d["banded"] and len(d["petals"]) == 16 and d["n"] == sum(sum(p) for p in d["petals"]) and d["dom"] == "SE"
    d = box.values(mk(wind_dir_bands=None).view("wx"))
    assert not d["banded"] and len(d["petals"]) == 16
    d = box.values(mk(wind_dir_bands=None, wind_dir_hist16=None).view("wx"))
    assert len(d["petals"]) == 8                                            # the eight sector counts of wind_dir_hist
    d = box.values(mk(wind_dir_bands=None, wind_dir_hist16=None, wind_dir_hist=None).view("wx"))
    assert d["petals"] == () and "---" in text("wind_rose", mk(wind_dir_bands=None, wind_dir_hist16=None, wind_dir_hist=None), 40, 6)[1]


def test_trace_needs_direction_history_and_aligns_speeds():
    box = WX.WxBox("wind_trace", OPT)
    d = box.values(mk(wind_history=[5.0] * 10).view("wx"))
    assert len(d["dirs"]) == 30 and len(d["speeds"]) == 10
    assert box.render_pixels(mk(wind_history=[5.0] * 10).view("wx"), ENV, 400, 200, 0).size == (400, 200)
    assert "---" in text("wind_trace", mk(wind_dir_history=None), 40, 6)[1]


def test_lightning_bands_zone_and_units():
    box = WX.WxBox("lightning", OPT)
    d = box.values(mk().view("wx"))
    assert d["zone"] == 1 and d["bands"] == (1, 6, 14, 8, 2) and d["sev"] == 3 and d["ago"] == 3
    d = box.values(mk(lightning_bands=None, lightning_band_edges=None, strikes=[[1, 3.0], [2, 7.0], [9, 50.0]]).view("wx"))
    assert d["bands"] == (1, 1, 0, 0, 1)                                     # counted from the strike list
    d = box.values(mk(dist_unit="mi", lightning_dist=4, lightning_bands=None, lightning_band_edges=None, strikes=None).view("wx"))
    assert d["edges"] == (3.0, 6.0, 12.0, 25.0) and d["zone"] == 1 and d["bands"] is None
    d = box.values(mk(lightning_band_edges=[40, 5, 20, 10], lightning_bands=[-3, 1, 2, 3, 4]).view("wx"))
    assert d["edges"] == (5.0, 10.0, 20.0, 40.0) and d["bands"] == (0, 1, 2, 3, 4)   # unsorted edges: the default rings
    quiet = mk(lightning_count=0, lightning_3h=0, lightning_dist=None, lightning_age=None, lightning_bands=[0] * 5)
    assert "none in 3 h" in text("lightning", quiet, 40, 3)[1]
    assert box.render_pixels(quiet.view("wx"), ENV, 300, 320, 0).size == (300, 320)


def test_sun_arc_times_from_facts_or_the_place():
    box = WX.WxBox("sun_arc", OPT)
    d = box.values(mk().view("wx"))
    assert d["set"] - d["rise"] == 13 * 60 and d["change"] == 2 and d["moon"] is not None
    d = WX.WxBox("sun_arc", {**OPT, "latitude": 52.0, "longitude": 4.0}).values(mk(sunrise_ts=None, sunset_ts=None, day_length_change=None).view("wx"))
    assert d["rise"] is not None and d["set"] > d["rise"] and d["change"] is not None
    d = box.values(mk(sunrise_ts=None, sunset_ts=None).view("wx"))
    assert d["rise"] is None and d["moon"] is not None
    assert box.render_pixels(mk(sunrise_ts=None, sunset_ts=None).view("wx"), ENV, 400, 225, 0).size == (400, 225)


def test_sun_token_is_stable_within_a_minute():
    box = WX.WxBox("sun_arc", OPT)
    assert box.pixel_state(mk().view("wx"), ENV, 0.0) == box.pixel_state(mk().view("wx"), ENV, 20.0)


def test_forecast_strip_columns_and_icons():
    box = WX.WxBox("forecast_strip", OPT)
    d = box.values(mk().view("wx"))
    assert [c[0] for c in d["cols"]] == ["Mon", "Tue", "Wed", "Thu", "Fri"]
    assert [c[1] for c in d["cols"]] == ["sun", "partly", "rain", "thunder", "cloudy"]
    from ttywall.render.gfx import wxextra as GX

    assert GX.forecast_columns(900, 330, 5) == 5 and GX.forecast_columns(300, 330, 5) == 2
    assert box.render_pixels(mk().view("wx"), ENV, 300, 330, 0).size == (300, 330)
    assert WX.WxBox("forecast_strip", {**OPT, "count": 3}).values(mk().view("wx"))["count"] == 3


def test_wind_dir_history_buckets():
    from ttywall.plugins.weatherflow import bucket_dirs

    out = bucket_dirs([(1, 350), (2, 10), (11, 90)], 0, 20, 4)
    assert out == [0, None, 90, None] or out[0] in (0, 360 % 360) and out[2] == 90 and out[1] is None
    assert bucket_dirs([], 0, 20, 3) == [None] * 3 and bucket_dirs([], 5, 5, 3) == []


def test_moon_times_from_facts_or_the_place():
    from ttywall.render.gfx.weatherdata import moon_times

    box = WX.WxBox("sun_arc", {**OPT, "latitude": 52.0, "longitude": 4.0})
    d = box.values(mk().view("wx"))
    assert d["moonrise"] is None or 0 <= d["moonrise"] < 1440
    assert d["moonrise"] is not None or d["moonset"] is not None
    rise, sset = moon_times(52.0, 4.0, 1_700_000_000 - 1_700_000_000 % 86400)
    assert rise is None or sset is None or rise != sset
    d = WX.WxBox("sun_arc", OPT).values(mk(moonrise_ts=int(T0), moonset_ts=int(T0) + 60).view("wx"))
    assert d["moonrise"] is not None and d["moonset"] - d["moonrise"] == 1
    assert WX.WxBox("sun_arc", OPT).render_pixels(mk(moonrise_ts=int(T0)).view("wx"), ENV, 720, 400, 0).size == (720, 400)


def test_new_strike_pulses_then_stops():
    box = WX.WxBox("lightning", OPT)
    v = mk(lightning_time=T0 - 5).view("wx")
    assert box.pixel_motion(v, ENV, 100.0) == 2.0
    assert {box._pulsing(v, 100.0), box._pulsing(v, 100.5)} == {0, 1}
    assert box.pixel_motion(v, ENV, 100.0 + WX.PULSE_S + 1) == 0.0
    old = WX.WxBox("lightning", OPT)
    assert old.pixel_motion(mk(lightning_time=T0 - 600).view("wx"), ENV, 100.0) == 0.0
    a, b = (box.render_pixels(v, ENV, 300, 320, 0), box.render_pixels(v, ENV, 300, 320, 0))
    assert a.size == (300, 320) and b.size == (300, 320)


def test_pulse_needs_motion_and_narrow_moon_line_keeps_times():
    box = WX.WxBox("lightning", OPT)
    v = mk(lightning_time=T0 - 5).view("wx")
    still = box.render_pixels(v, ENV, 300, 320, 100.6)       # never asked for motion (motion: off): no bright frame
    plain = WX.WxBox("lightning", OPT).render_pixels(v, ENV, 300, 320, 100.6)
    assert still.tobytes() == plain.tobytes()
    box.pixel_motion(v, ENV, 100.0)
    assert box.render_pixels(v, ENV, 300, 320, 100.6).tobytes() != plain.tobytes()
    _, out = text("sun_arc", mk(moonrise_ts=int(T0) - 3 * 3600, moonset_ts=int(T0) + 9 * 3600), 40, 8)
    line = out.split("\n")[3]
    assert "rise" in line and "set" in line and line.rstrip().endswith(":00")


# ---- set 3 (#565) ----------------------------------------------------------------------------------------------


def test_light_sky_values():
    d = WX.WxBox("light_gauge", OPT).values(mk().view("wx"))
    assert (d["lux"], d["word"], d["est"], d["solar"]) == (48000.0, "Daylight", False, 812.0)
    d = WX.WxBox("light_gauge", OPT).values(mk(illuminance=None).view("wx"))
    assert d["est"] and d["lux"] == round(812 * WX.LUX_PER_WM2)
    d = WX.WxBox("sky_strip", OPT).values(mk(visibility=3, dist_unit="mi").view("wx"))
    assert (d["cword"], d["vis"], d["vword"], d["vtext"]) == ("Scattered", 4.83, "Poor", "3.0 mi")
    assert WX.WxBox("sky_strip", OPT).values(mk(cloud_cover=None, visibility=None).view("wx"))["cword"] == ""


def test_precip_kinds_and_next_rain():
    box = WX.WxBox("precip", OPT)
    assert box.values(mk(condition_code="snow", rain_rate=0).view("wx"))["kind"] == "snow"
    dry = box.values(mk(condition_code="clear", rain_rate=0,
                        hourly=[{"time": "2026-12-21T14:00", "code": 61, "pop": 70}]).view("wx"))
    assert dry["kind"] == "none" and "next rain about 14:00" in dry["next"]
    assert box.values(mk(condition_code="clear", rain_rate=1.0).view("wx"))["kind"] == "rain"


def test_precip_flash_on_rain_start_only():
    WX._rain_seen.clear()
    dry, wet = mk(rain_rate=0).view("wx"), mk(rain_rate=2.0).view("wx")
    assert WX.WxBox("precip", OPT)._rain_start(wet, 0.0) is None      # a first look at a wet source never flashes
    WX._rain_seen.clear()
    # the render pass makes a new box on every data change (when rain starts): the dry look must survive that
    assert WX.WxBox("precip", OPT)._rain_start(dry, 0.0) is None
    box = WX.WxBox("precip", OPT)
    assert box._rain_start(wet, 1.0) in (0, 1)
    assert box.pixel_motion(wet, ENV, 2.0) == 2.0
    assert WX.WxBox("precip", OPT).render_pixels(wet, ENV, 480, 260, 2.6).size == (480, 260)
    assert box._rain_start(wet, 1.0 + WX.RAIN_START_S + 1) is None
    # a dry look long ago (nobody showed the source) does not make the next wet look "starting"
    WX._rain_seen.clear()
    WX.WxBox("precip", OPT)._rain_start(dry, 0.0)
    assert WX.WxBox("precip", OPT)._rain_start(wet, WX.RAIN_LOOK_S + 5) is None
    # the Tempest's rain-start event (``raining``) starts it before the rate shows rain
    WX._rain_seen.clear()
    WX.WxBox("precip", OPT)._rain_start(mk(rain_rate=0, raining=False).view("wx"), 0.0)
    assert WX.WxBox("precip", OPT)._rain_start(mk(rain_rate=0, raining=True).view("wx"), 1.0) in (0, 1)
    WX._rain_seen.clear()


def test_precip_type_wins_over_condition():
    box = WX.WxBox("precip", OPT)
    d = box.values(mk(condition_code="rain", precip_type="none", rain_rate=0).view("wx"))
    assert d["kind"] == "none" and d["word"] == "No precipitation"
    d = box.values(mk(condition_code="clear", precip_type="rain+hail", rain_rate=3.0).view("wx"))
    assert d["kind"] == "rain+hail" and d["word"] == "Rain and hail"
    assert box.render_pixels(mk(precip_type="rain+hail", rain_rate=3.0).view("wx"), ENV, 480, 260, 0).size == (480, 260)
    assert box.values(mk(condition_code="clear", rain_rate=0, raining=True).view("wx"))["kind"] == "rain"


def test_today_values_and_pictures():
    d = WX.WxBox("today", {**OPT, "latitude": 52.0, "longitude": 4.0}).values(mk().view("wx"))
    assert (d["hi"], d["lo"], d["icon"], d["pop"]) == (27.0, 14.0, "rain", 10.0) and d["rise"] is not None
    for kind in ("light_gauge", "sky_strip", "precip", "today"):
        for store in (mk(), Store(clock=FakeClock(T0))):
            assert WX.WxBox(kind, OPT).render_pixels(store.view("wx"), ENV, 480, 260, 0).size == (480, 260)


# ---- set 4 (#565) -----------------------------------------------------------------------------------------------


def test_comfort_words_and_computed_dew_point():
    box = WX.WxBox("comfort", OPT)
    d = box.values(mk().view("wx"))
    assert (d["word"], d["tone"], d["dew"]) == ("Comfortable", "good", 12.0)
    assert box.values(mk(temperature=35).view("wx"))["word"] == "Hot"
    assert box.values(mk(temperature=2, humidity=60).view("wx"))["word"] == "Cold"
    assert box.values(mk(dew_point=22).view("wx"))["word"] == "Oppressive"
    assert box.values(mk(humidity=95).view("wx"))["word"] == "Damp"
    assert box.values(mk(temperature=30, humidity=95, dew_point=None).view("wx"))["word"] == "Oppressive"   # not "Damp"
    assert box.values(mk(temperature=35, humidity=95).view("wx"))["word"] == "Hot"
    d = box.values(mk(dew_point=None, temperature=20, humidity=50).view("wx"))
    assert abs(d["dew"] - 9.3) < 0.2                                       # Magnus
    d = box.values(mk(temperature=68, humidity=50, dew_point=None, temp_unit="F", feels_like=None).view("wx"))
    assert d["fahr"] and abs(d["dew"] - 48.7) < 0.5 and d["word"] == "Comfortable"
    assert box.values(mk(humidity=None).view("wx"))["word"] == ""


def test_air_quality_levels_scales_and_pollen():
    box = WX.WxBox("air_quality", OPT)
    d = box.values(mk().view("wx"))
    assert (d["aqi"], d["scale"], d["level"], d["word"]) == (34.0, "eu", 1, "Fair")
    assert [g[0] for g in d["gases"]] == ["PM2.5", "PM10", "O3", "NO2", "SO2"]
    assert d["pollen"] == (("tree", 16.0, 2), ("grass", 55.0, 3))
    d = box.values(mk(aqi=161, aqi_scale="us").view("wx"))
    assert (d["scale"], d["level"], d["word"]) == ("us", 3, "Unhealthy")
    d = box.values(mk(aqi=None, pm2_5=None, pm10=None, ozone=None, no2=None, so2=None, pollen_tree=None, pollen_grass=None).view("wx"))
    assert d["aqi"] is None and d["gases"] == () and d["pollen"] == ()
    assert "---" in text("air_quality", mk(aqi=None, pm2_5=None, pm10=None, ozone=None, no2=None, so2=None, pollen_tree=None, pollen_grass=None), 40, 6)[1]
    for kind in ("comfort", "air_quality"):
        for store in (mk(), Store(clock=FakeClock(T0))):
            assert WX.WxBox(kind, OPT).render_pixels(store.view("wx"), ENV, 480, 260, 0).size == (480, 260)


def test_rose_span_from_the_history_lists():
    dirs = [270.0] * 36 + [90.0] * 36                                      # 72 points = 12 h (10 minute buckets)
    over = dict(wind_dir_history_long=dirs, wind_history_long=[10.0] * 72, history_long_hours=12.0, wind_unit="km/h", wind_dir_history=None)
    d = WX.WxBox("wind_rose", {**OPT, "span": "6h"}).values(mk(**over).view("wx"))
    assert d["n"] == 36 and d["dom"] == "E" and d["window"] == "last 6 h" and d["banded"]
    d = WX.WxBox("wind_rose", {**OPT, "span": "1h"}).values(mk(**over).view("wx"))
    assert d["n"] == 6 and d["window"] == "last 1 h"
    d = WX.WxBox("wind_rose", {**OPT, "span": "24h"}).values(mk(**over).view("wx"))      # only 12 h kept: says so
    assert d["n"] == 72 and d["window"] == "last 12.0 h (of 24 h)" and d["share"] == 50
    d = WX.WxBox("wind_rose", {**OPT, "span": "1h"}).values(mk(wind_dir_history_long=None).view("wx"))   # the short list (6 h, 30 points)
    assert d["n"] == 5 and d["window"] == "last 1 h"
    d = WX.WxBox("wind_rose", {**OPT, "span": "6h"}).values(mk(wind_dir_history=None, wind_dir_history_long=None).view("wx"))
    assert d["petals"] == () and d["window"] == ""
    d = WX.WxBox("wind_rose", {**OPT, "span": "6h"}).values(mk(**{**over, "wind_history_long": None}).view("wx"))
    assert not d["banded"] and d["n"] == 36
    assert WX.WxBox("wind_rose", {**OPT, "span": "6h"}).render_pixels(mk(**over).view("wx"), ENV, 600, 600, 0).size == (600, 600)
    assert check_pages(_page("wind_rose", {"span": "6h"}).pages, {}, ()) == []
    assert check_pages(_page("wind_rose", {"span": "2h"}).pages, {}, ())
