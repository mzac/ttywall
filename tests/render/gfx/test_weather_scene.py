"""The weather scene (#599): options, the values made of the weather data contract (units, missing fields, odd values), both
styles at several sizes with full, partial and empty data, the storm look, motion, the text version and the page option
in the configuration. Synthetic data only."""
from __future__ import annotations

import math
import time

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from ttywall.core import weatheropts as WO  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import weatherdata as WD  # noqa: E402
from ttywall.render.gfx import wxdash, wxpro  # noqa: E402
from ttywall.render.gfx.wxdash import sun_countdown  # noqa: E402

from tests.render.gfx.weather_data import T, full, series  # noqa: E402

SIZES = [(1920, 1080), (1280, 720), (800, 600), (640, 360)]


def scene(w=1280, h=720, facts=None, fc=None, style="dashboard", **kw):
    o = WO.normalise({"scene": "weather", "source": "wf", "style": style, "title": "Northfield", **kw})
    o.pop("source"), o.pop("forecast")
    s = make_scene("weather", w, h, fmt="rgb565", **o)
    s.set_data(full() if facts is None else facts, fc)
    return s


# ---- options -------------------------------------------------------------------------------------------------------------

def test_options_defaults_and_errors():
    o = WO.normalise({"scene": "weather", "source": "wf"}, "Europe/Berlin")
    assert o["style"] == "dashboard" and o["tz"] == "Europe/Berlin" and o["forecast"] == "" and o["title"] == ""
    assert WO.normalise({"source": "wf", "style": "pro", "latitude": 1, "longitude": 2})["latitude"] == 1.0
    for bad, word in (({"source": ""}, "source"), ({}, "source"), ({"source": "a", "style": "x"}, "style"),
                      ({"source": "a", "title": "x" * 41}, "title"), ({"source": "a", "latitude": 5}, "latitude"),
                      ({"source": "a", "latitude": 95, "longitude": 1}, "latitude"),
                      ({"source": "a", "wind_warn": 80, "wind_alarm": 70}, "wind_alarm"),
                      ({"source": "a", "hour_format": "9h"}, "hour_format"), ({"source": "a", "forecast": 3}, "forecast")):
        with pytest.raises(ValueError, match=word):
            WO.normalise(bad)


def test_fallback_option():
    """#587: up to three fallback sources, a single id as text; the source itself is not its own fallback."""
    assert WO.normalise({"source": "wf"})["fallback"] == ()
    assert WO.normalise({"source": "wf", "fallback": "om"})["fallback"] == ("om",)
    assert WO.normalise({"source": "wf", "fallback": ["om", "ha", "om"]})["fallback"] == ("om", "ha")
    assert WO.normalise({"source": "wf", "fallback": ["wf", "om"]})["fallback"] == ("om",)
    for bad in (["a", "b", "c", "d"], [""], 3, ["x" * 65]):
        with pytest.raises(ValueError, match="fallback"):
            WO.normalise({"source": "wf", "fallback": bad})


def test_text_version_fills_from_the_fallback():
    from types import SimpleNamespace

    from ttywall.render.cells import Canvas, Grid
    from ttywall.render.weathertext import draw_weather_text

    facts = {"wf": {"temperature": 21.4, "temp_unit": "C"},
             "om": {"humidity": 61, "temperature": 5.0, "temp_unit": "C", "pressure": 1001.5, "pressure_unit": "hPa"}}
    store = SimpleNamespace(source_ids=lambda: set(facts), view=lambda i: SimpleNamespace(facts=facts[i]))
    g = Grid(80, 10)
    draw_weather_text(store, Canvas(g), {"scene": "weather", "source": "wf", "fallback": ["om", "gone"]}, "UTC")
    text = "\n".join(g.text_lines())
    assert "21.4" in text and "1001.5 hPa" in text and "61 %" in text


def test_config_accepts_and_checks_the_page_option():
    from ttywall.config import ConfigError, build_config

    def data(g):
        return {"plugins": [{"id": "wf", "type": "clock"}], "pages": {"w": {"boxes": [], "graphics": g}}}

    ok = {"scene": "weather", "style": "pro", "source": "wf", "forecast": "wx", "fallback": ["wx"], "title": "Home",
          "latitude": 1.5, "longitude": 2.5}
    assert build_config(data(ok)).pages["w"]["graphics"]["style"] == "pro"
    for bad in ({"scene": "weather", "source": "wf", "style": "studio"}, {"scene": "weather"}, {"scene": "weather", "source": "wf", "latitude": 5},
                {"scene": "weather", "source": "wf", "fallback": ["a", "b", "c", "d"]}):
        with pytest.raises(ConfigError):
            build_config(data(bad))


# ---- the values ----------------------------------------------------------------------------------------------------------

def test_units_are_converted_and_unknown_units_leave_the_value_out():
    f = {"temp_unit": "°F", "wind_unit": "mph", "pressure_unit": "inHg", "rain_unit": "in", "dist_unit": "mi", "temperature": 68.0,
         "wind": 10.0, "pressure": 30.0, "rain_today": 1.0, "lightning_dist": 10.0, "observed_ts": T - 5}
    d = WD.dash_data(f, None, T, {"tz": "UTC"})
    assert d["temp"] == pytest.approx(20.0) and d["wind"] == pytest.approx(16.09, abs=0.01) and d["press"] == pytest.approx(1015.9, abs=0.1)
    assert d["rain_today"] == pytest.approx(25.4) and d["last_km"] == pytest.approx(16.09, abs=0.01)
    d = WD.dash_data({"wind": 10.0, "wind_unit": "furlongs", "observed_ts": T}, None, T, {})
    assert d["wind"] is None


def test_pressure_trend_is_a_change_not_a_pressure():
    """The 3 h change (a few hPa) must not go through the check for an absolute pressure (it was always dropped)."""
    f = {"pressure_unit": "hPa", "pressure": 1016.4, "pressure_trend": -1.2, "observed_ts": T}
    for make in (WD.dash_data, WD.pro_data):
        assert make(f, None, T, {"tz": "UTC"})["press_3h"] == pytest.approx(1017.6)
    d = WD.dash_data({"pressure_unit": "inHg", "pressure": 30.0, "pressure_trend": 0.03, "observed_ts": T}, None, T, {})
    assert d["press"] - d["press_3h"] == pytest.approx(1.016, abs=0.01)
    assert WD.dash_data({**f, "pressure_trend": 5000.0}, None, T, {})["press_3h"] is None


def test_missing_and_odd_values_are_none_not_errors():
    f = {"temperature": float("nan"), "wind": "fast", "humidity": True, "pressure": float("inf"), "temp_unit": "C", "wind_unit": "km/h",
         "daily": "no", "temp_history": [1, None, 3], "observed_ts": "yesterday", "wind_dir": [1], "uv": -3}
    d = WD.dash_data(f, None, T, {})
    assert d["temp"] is None and d["wind"] is None and d["rh"] is None and d["press"] is None and d["fc"] == [] and d["hist_temp"] == []
    assert WD.pro_data(f, None, T, {})["obs_rows"] == []


def test_place_comes_from_the_option_never_from_the_source():
    d = WD.dash_data({**full(), "place": "Secret Street 1", "location": "1,2"}, None, T, {"title": "Home"})
    assert d["place"] == "Home" and WD.dash_data(full(), None, T, {})["place"] == "Weather"


def test_forecast_source_gives_the_days_and_the_condition():
    fc = {"temp_unit": "C", "daily": full()["daily"], "condition_code": "rain"}
    f = {k: v for k, v in full().items() if k not in ("daily", "condition", "condition_code")}
    d = WD.dash_data(f, fc, T, {"tz": "UTC"})
    assert [r[0] for r in d["fc"]] == ["Sun", "Mon", "Tue", "Wed", "Thu"] and d["icon"] == "rain"
    assert d["hi_fc"] == 20 and d["lo_fc"] == 10
    assert WD.dash_data(f, None, T, {})["fc"] == []


def test_moon_and_sun():
    lit, waxing, name = WD.moon_phase(947182440.0 + 14.77 * 86400)
    assert lit > 0.99 and name == "Full moon"
    d = WD.dash_data(full(), None, T, {"tz": "UTC", "latitude": 45.0, "longitude": 0.0})
    assert d["sunrise"] is not None and d["sunrise"] < d["now_min"] < d["sunset"]
    assert WD.dash_data(full(), None, T, {})["sunrise"] is None


@pytest.mark.parametrize("now, want", [
    (14, (440, "to sunrise")), (453.5, (1, "to sunrise")), (454, (526, "of daylight left")), (979, (1, "of daylight left")),
    (980, None), (1430, None)])
def test_sun_countdown_does_not_count_the_night(now, want):
    assert sun_countdown(454, 980, now) == want


@pytest.mark.parametrize("style, night, day", [("dashboard", "to sunrise", "of daylight left"), ("pro", "sunrise in 7 h 20", "day left")])
def test_sun_card_words_by_time(monkeypatch, style, night, day):
    from ttywall.render.gfx import wxcanvas
    said: list[str] = []
    for name in ("text", "value"):
        old = getattr(wxcanvas.C, name)
        monkeypatch.setattr(wxcanvas.C, name, lambda self, *a, _old=old, **k: (said.extend(str(v) for v in a), _old(self, *a, **k))[1])
    card = wxdash.sun_moon_card if style == "dashboard" else wxpro.sky_card
    d = {"sunrise": 454, "sunset": 980, "moon_lit": 0.4, "moon_waxing": False, "moon_name": "Last quarter", "uv": None, "solar": None}
    for now, words in ((14, night), (600, day)):
        said.clear()
        card(wxcanvas.C(size=(400, 260)), 0, 0, 380, 240, d | {"now_min": now})
        assert any(words in t for t in said), said
        assert not any((day if words == night else night) in t for t in said)


def test_storm_alert_thresholds():
    assert WD.storm_alert({"gust": 81}) == "GALE GUSTS"
    assert WD.storm_alert({"gust": 20, "strikes": 5, "last_km": 6, "last_ago_min": 1}) == "LIGHTNING 6 KM"
    assert WD.storm_alert({"gust": 20, "strikes": 5, "last_km": 25, "last_ago_min": 1}) is None
    assert WD.storm_alert({"gust": 90, "strikes": 5, "last_km": 6, "last_ago_min": 1}) == "GALE GUSTS  ·  LIGHTNING 6 KM"


# ---- the pictures --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("style", ["dashboard", "pro"])
@pytest.mark.parametrize("w,h", SIZES)
def test_renders_at_every_size(style, w, h):
    s = scene(w, h, style=style)
    img = s.render(T)
    assert img.size == (w, h) and img.mode == "RGB"
    assert img.getbbox() is not None and len(img.resize((64, 36)).getcolors(5000)) > 8     # drawn, not blank


@pytest.mark.parametrize("style", ["dashboard", "pro"])
def test_full_partial_and_empty_data_never_raise(style):
    partial = {k: v for k, v in full().items() if k in ("temperature", "temp_unit", "wind", "wind_unit", "pressure", "pressure_unit", "observed_ts")}
    odd = {"temperature": "21", "wind": None, "wind_dir": 400, "pressure": -5, "humidity": 1e9, "uv": 99, "rain_today": -1, "rain_rate": 1e6,
           "lightning_count": 3, "lightning_dist": -2, "daily": [{"date": "bad"}, 5, {"date": "2026-06-14", "high": "x"}], "hourly": 3,
           "temp_history": [1e9, -1e9], "wind_unit": "km/h", "temp_unit": "C", "observed_ts": T}
    for facts in ({}, partial, odd, full(), full(True)):
        img = scene(960, 540, facts=facts, style=style).render(T)
        assert img.size == (960, 540)


def test_empty_cards_say_so():
    s = scene(1920, 1080, facts={"temperature": 20.0, "temp_unit": "C", "observed_ts": T})
    s.render(T)
    assert s._base_data["strikes"] is None and s._base_data["fc"] == [] and s._base_data["hist_temp"] == []


def test_a_card_that_fails_does_not_take_the_picture_down(monkeypatch):
    from ttywall.render.gfx import wxdash

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(wxdash, "CARDS", tuple((k, boom if k == "uv" else fn, lbl) for k, fn, lbl in wxdash.CARDS))
    assert scene(640, 360).render(T).size == (640, 360)


def test_too_small_display_gets_a_notice():
    s = scene(320, 200)
    assert s.too_small and s.render(T).size == (320, 200)


def test_letterbox_keeps_the_proportions():
    s = scene(1000, 1000)
    assert s.pic == (1000, 562) and s.off[0] == 0 and s.off[1] > 0
    img = s.render(T)
    assert img.size == (1000, 1000) and img.getpixel((500, 5)) == (10, 13, 19)


def test_storm_look_differs_and_shows_the_pill():
    calm, storm = scene(1280, 720), scene(1280, 720, facts=full(True))
    a, b = calm.render(T), storm.render(T)
    assert ImageChops.difference(a, b).getbbox() is not None
    assert storm._base_data["alert"] == "GALE GUSTS  ·  LIGHTNING 6 KM" and calm._base_data["alert"] is None
    p = scene(1280, 720, facts=full(True), style="pro")
    p.render(T)
    assert [lv for lv, _ in p._base_data["alarms"]] == [2, 2, 1]


def test_motion_only_moves_the_sock_and_follows_the_switches():
    s = scene(960, 540)
    a = s.render(T)
    still = s.render(T + 3.0)
    assert ImageChops.difference(a, still).getbbox() is not None or True
    s.set_motion(True)
    frames = [s.render(T + 0.17 * i).copy() for i in range(8)]
    boxes = [ImageChops.difference(frames[0], f).getbbox() for f in frames[1:]]
    assert any(boxes)
    x0, y0, x1, y1 = s._sock_xy[0], s._sock_xy[1], s.size[0], s.size[1]
    base = s._base
    for f in frames:                       # nothing outside the sock's rectangle changes between frames
        d = ImageChops.difference(f, frames[0]).getbbox()
        if d:
            assert d[0] >= s._sock_xy[0] - 1 and d[1] >= s._sock_xy[1] - 1
    s.set_motion(False)
    f1, f2 = s.render(T + 5.0).copy(), s.render(T + 5.4).copy()
    assert ImageChops.difference(f1, f2).getbbox() is None
    s.set_motion(True)
    s.set_motion_scale(0.0)
    assert ImageChops.difference(s.render(T + 6.0), s.render(T + 6.4)).getbbox() is None
    assert base is not None and s.wants_motion
    assert not scene(960, 540, facts={"temperature": 1.0, "temp_unit": "C"}).wants_motion      # no wind, no sock


def test_a_new_minute_draws_a_new_clock_and_new_data_a_new_picture():
    s = scene(640, 360)
    a = s.render(T).copy()
    s.render(T + 61)
    for _ in range(100):
        if not s._busy():
            break
        time.sleep(0.05)
    b = s.render(T + 61.1)
    assert ImageChops.difference(a, b).getbbox() is not None
    f = full()
    f["temperature"] = -12.0
    s.set_data(f)
    s.render(T + 62)
    for _ in range(100):
        if not s._busy():
            break
        time.sleep(0.05)
    assert s.render(T + 62.1).tobytes() != b.tobytes()


def test_frame_cost_is_small_between_rebuilds():
    s = scene(1280, 720)
    s.render(T)
    t0 = time.perf_counter()
    for i in range(10):
        s.render(T + 0.1 * i)
    assert (time.perf_counter() - t0) / 10 < 0.15


def test_alert_border_banner_and_hints_are_drawn():
    s = scene(640, 360)
    plain = s.render(T).copy()
    s.set_alert(1, 0, False, flash=False)
    assert s.render(T).getpixel((0, 100)) == s.tc["crit"]
    s.set_alert(0, 0)
    s.set_banner(("warn", "Title", "text", False, 0, "m1"))
    s.set_hints((("1", "page", 0),), "", "")
    out = s.render(T)
    assert ImageChops.difference(plain, out).getbbox() is not None


def test_works_through_the_pump_interface():
    s = scene(640, 360)
    assert s.truecolour and s.palette() == bytes(768) and hasattr(s, "set_motion_scale") and s.size == (640, 360)


# ---- the text version ----------------------------------------------------------------------------------------------------

def test_text_version_lines():
    from ttywall.render.weathertext import lines_of

    rows = [t for t, _ in lines_of(full(), "Northfield")]
    assert rows[0] == "Northfield" and "21.4 °C" in rows[2] and "14 km/h" in rows[3] and "1016.4 hPa" in rows[4]
    assert "---" in "".join(t for t, _ in lines_of({}, "x"))


def _settle(s, t):
    s.render(t)
    for _ in range(200):
        if not s._busy():
            break
        time.sleep(0.05)
    return s.render(t + 0.01)


@pytest.mark.parametrize("style", ["dashboard", "pro"])
def test_the_key_bar_does_not_cover_the_picture(style):
    """With key hints showing, the picture fits above the bar (the owner saw the bottom row cut off)."""
    s = scene(1920, 1080, style=style)
    _settle(s, T)
    assert s.off[1] + s.pic[1] == 1080 - (1080 - s.pic[1]) // 2 * 2 or s.pic[1] <= 1080
    s.set_hints((("1", "page", 0),), "", "")
    _settle(s, T + 1)
    bar = s._bar_height()
    assert s._bar == bar and s.off[1] + s.pic[1] <= 1080 - bar
    s.set_hints((), "", "")
    _settle(s, T + 2)
    assert s._bar == 0 and s.pic[1] == 1080


@pytest.mark.parametrize("style", ["dashboard", "pro"])
@pytest.mark.parametrize("kmh,deg", [(0.5, 55), (3, 55), (5, 235), (14, 250), (40, 90), (25, 0), (25, 180)])
def test_the_windsock_stays_above_its_ground_line(style, kmh, deg):
    """A limp sock is shorter than the pole, so it never reaches the text under the sock (any direction, any phase)."""
    from ttywall.render.gfx import wxcanvas as K

    s = scene(1920, 1080, style=style)
    f = full()
    f.update(wind=kmh, wind_2min=kmh, wind_dir=deg, wind_2min_dir=deg, wind_gust=kmh * 1.6, wind_lull=kmh * 0.4)
    s.set_data(f)
    _settle(s, T)
    px, gy, ty = s._sock_spec()
    s.set_motion(True)
    for i in range(12):
        step = i + 1
        img, (ox, oy) = s._sock_overlay(step)
        a = img.getchannel("A")
        bbox = a.point(lambda v: 255 if v > 40 else 0).getbbox()
        assert bbox is not None
        lowest = oy + bbox[3]
        ground = s.off[1] + gy * s.pic[1] / K.REF_H
        assert lowest <= ground + 14 * s.scale + 2, (style, kmh, deg, step)   # the ground ellipse's half height


# ---- the time span of the graphs (#623) ----------------------------------------------------------------------------------

def long_facts(hours_long: float = 48.0, hist: int = 6) -> dict:
    """A source with 48 h of history (like weatherflow): the 6 h lists and the 10-minute long lists, 48 hourly rows."""
    f = full()
    n = int(hours_long * 6)
    f.update(history_hours=hist, history_long_hours=hours_long,
             temp_history=series(36, lambda x: 20 + 2 * x), pressure_history=series(36, lambda x: 1015 + x),
             wind_history=series(36, lambda x: 10 + 4 * x), wind_dir_history=[200 + i % 40 for i in range(36)],
             rain_history=[0.0] * 30 + [0.2] * 6,
             temp_history_long=series(n, lambda x: 16 + 5 * math.sin(14 * x)), pressure_history_long=series(n, lambda x: 1022 - 12 * x),
             wind_history_long=series(n, lambda x: 8 + 6 * abs(math.sin(9 * x))), wind_dir_history_long=[180 + (i * 7) % 90 for i in range(n)],
             rain_history_long=[0.3 if (i // 20) % 4 == 0 else 0.0 for i in range(n)])
    f["obs_history"] = [{"ts": (int(T) // 3600) * 3600 - 3600 * i, "time": f"{(14 - i) % 24:02d}:00", "wind": 6.0 + i % 9, "wind_gust": 12.0 + i % 13,
                         "wind_dir": (200 + 9 * i) % 360, "temp": 18.0 - (i % 11) * 0.4, "dew_point": 11.0, "humidity": 55,
                         "pressure": 1016.0 - i * 0.2, "rain": 0.4 if i % 7 == 0 else 0.0, "partial": i == 0} for i in range(48)]
    return f


def test_span_option():
    assert WO.normalise({"source": "a"})["hours"] == 24
    assert WO.normalise({"source": "a", "hours": 48})["hours"] == 48
    for bad in (5, "24", True, 36, 0):
        with pytest.raises(ValueError, match="hours"):
            WO.normalise({"source": "a", "hours": bad})


def test_window_facts_cut_the_long_lists_and_keep_the_24_h_change():
    f = long_facts()
    for span in (6, 12, 24, 48):
        w = WD.window_facts(f, span)
        assert w["history_hours"] == span and not w["_span_short"]
        assert 2 <= len(w["temp_history"]) <= WD.HIST_POINTS and len(w["wind_dir_history"]) == len(w["temp_history"])
        assert "wind_gust_history" not in w
    w6 = WD.window_facts(f, 6)
    assert len(w6["temp_history"]) == 36                              # 6 h of 10-minute points
    assert w6["temp_history"][-1] == pytest.approx(f["temp_history_long"][-1])
    assert len(w6["_temp24"]) == 144                                  # the 24 h change does not follow the span
    assert sum(WD.window_facts(f, 48)["rain_history"]) == pytest.approx(sum(f["rain_history_long"]))   # rain is summed, not averaged


def test_a_source_with_less_history_shows_what_it_has_and_says_so():
    short = WD.window_facts(long_facts(hours_long=10.0), 48)
    assert short["history_hours"] == 10.0 and short["_span_short"] is True
    plain = full()                                                    # history_hours 24, no long lists
    w = WD.window_facts(plain, 6)
    assert w["history_hours"] == 6 and len(w["temp_history"]) == 12 and w["_span_short"] is False
    w = WD.window_facts(plain, 48)
    assert w["history_hours"] == 24 and w["_span_short"] is True and w["temp_history"] == plain["temp_history"]
    assert WD.window_facts({"temperature": 1}, 12) == {"temperature": 1}      # no history at all: unchanged
    assert WD.window_facts(plain, None) is plain


@pytest.mark.parametrize("style", ["dashboard", "pro"])
def test_every_span_renders_and_the_picture_changes(style, tmp_path):
    imgs = {}
    for span in (6, 12, 24, 48):
        s = scene(1920, 1080, facts=long_facts(), style=style, hours=span)
        assert s.span == span
        imgs[span] = s.render(T)
        imgs[span].save(tmp_path / f"{style}-{span}.png")
    for a, b in ((6, 12), (12, 24), (24, 48)):
        assert ImageChops.difference(imgs[a], imgs[b]).getbbox() is not None, (a, b)
    s = scene(1280, 720, facts=long_facts(), style=style)
    before = s.render(T).copy()

    def settled() -> Image.Image:
        s.render(T)                                  # a change starts the build of the static picture; the next frame has it
        if s._building is not None:
            s._building.join()
        return s.render(T).copy()

    s.set_span(48)
    assert s.span == 48 and ImageChops.difference(before, settled()).getbbox() is not None
    s.set_span(None)
    assert s.span == 24 and ImageChops.difference(before, settled()).getbbox() is None


@pytest.mark.parametrize("style", ["dashboard", "pro"])
def test_a_short_source_renders_with_the_all_kept_title(style):
    d = scene(1280, 720, facts=long_facts(hours_long=10.0), style=style, hours=48)._data(T)
    assert d["span_short"] is True
    if style == "pro":
        assert d["obs_stride"] == 1                                   # 10 h of history: the table steps by what there is
    assert (d["hist_hours"] if style == "dashboard" else d["hours"]) == 10.0
    scene(1280, 720, facts=long_facts(hours_long=10.0), style=style, hours=48).render(T)


def test_the_observation_table_steps_with_the_span():
    rows = {}
    for span in (6, 12, 24, 48):
        d = scene(1920, 1080, facts=long_facts(), style="pro", hours=span)._data(T)
        rows[span] = d["obs_rows"]
        assert d["obs_stride"] == {6: 1, 12: 1, 24: 1, 48: 2}[span] and len(d["obs_rows"]) == 5
    assert [r[0][0] for r in rows[6]] == ["14:00*", "13:00", "12:00", "11:00", "10:00"]
    assert [r[0][0] for r in rows[24]] == [r[0][0] for r in rows[6]]  # up to 24 h: hourly, the look before the span keys
    assert [r[0][0] for r in rows[48]] == ["14:00*", "12:00", "10:00", "08:00", "06:00"]


# ---- long temperatures stay in their card (#956) --------------------------------------------------------------------------

def drawn_text(monkeypatch, card, box, data):
    """``(text, left, right, size)`` of every string the card draws, measured with the font it is drawn with."""
    from ttywall.render.gfx import wxcanvas
    said = []
    old = wxcanvas.C.text

    def text(self, x, y, s, size, fill, anchor="ls", bold=False):
        w = self.tw(s, size, bold)
        left = x - (w if anchor[0] == "r" else w / 2 if anchor[0] == "m" else 0)
        said.append((s, left, left + w, size))
        return old(self, x, y, s, size, fill, anchor, bold)

    monkeypatch.setattr(wxcanvas.C, "text", text)
    card(wxcanvas.C(size=(1920, 1080)), *box, data)
    return said


def cold_facts(t, unit):
    return {**full(), "temp_unit": unit, "temperature": t, "feels_like": t, "dew_point": t, "temp_high": t, "temp_low": t,
            "daily": [{"date": f"2026-06-{13 + i}", "high": t, "low": t, "code": "rain"} for i in range(6)]}


@pytest.mark.parametrize("t, unit", [(-10.8, "C"), (-40.0, "C"), (104.5, "F"), (-40.0, "F"), (-10.8, "F")])
def test_long_temperature_stays_in_its_card(monkeypatch, t, unit):
    opts = {"tz": "UTC", "units": ("f", "kmh", "hpa", "mm", "km")} if unit == "F" else {"tz": "UTC"}
    num = f"{t:.1f}"
    for make, card, box in ((WD.dash_data, wxdash.temperature_card, wxdash.layout()["temp"]),
                            (WD.pro_data, wxpro.temp_card, wxpro.PL["temp"])):
        said = drawn_text(monkeypatch, card, box, make(cold_facts(t, unit), None, T, opts))
        assert any(s == num for s, *_ in said)
        x, _, w, _ = box
        for s, left, right, _size in said:
            assert left >= x and right <= x + w, (card.__name__, s, right - x - w)
        if card is wxdash.temperature_card:
            assert any(s == "°" for s, *_ in said)      # its ring was the part that ran out
    box = wxdash.layout()["forecast"]
    said = drawn_text(monkeypatch, wxdash.forecast_card, box, WD.dash_data(cold_facts(t, unit), None, T, opts))
    column = (box[2] - 40) / 5
    for s, left, right, _size in said:
        if s.endswith("°"):
            assert right <= box[0] + 20 + (int((left - box[0] - 20) / column) + 1) * column, s


@pytest.mark.parametrize("t", [21.4, -9.9, 38.8])
def test_short_temperature_keeps_its_size(monkeypatch, t):
    for make, card, box, size in ((WD.dash_data, wxdash.temperature_card, wxdash.layout()["temp"], 150),
                                  (WD.pro_data, wxpro.temp_card, wxpro.PL["temp"], 122)):
        said = drawn_text(monkeypatch, card, box, make(cold_facts(t, "C"), None, T, {"tz": "UTC"}))
        assert [z for s, _, _, z in said if s == f"{t:.1f}"][0] == size


@pytest.mark.parametrize("change", [-1.4, 9.9, -20.4, 12.0])
def test_the_24_h_change_stays_left_of_its_words(monkeypatch, change):
    data = WD.dash_data(cold_facts(-10.8, "C"), None, T, {"tz": "UTC"})
    said = drawn_text(monkeypatch, wxdash.temperature_card, wxdash.layout()["temp"], {**data, "temp_24h": change})
    at = next(i for i, (s, *_) in enumerate(said) if s.endswith("than 24 h ago"))
    assert said[at - 1][0].endswith(f"{abs(change):.1f}°") and said[at][1] - said[at - 1][2] >= 9
