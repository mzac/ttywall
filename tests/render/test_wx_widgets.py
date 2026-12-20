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
         "humidity": 58, "uv": 7.2, "solar": 812}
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
        "humidity": ("58", "dew"), "rain_gauge": ("12.4", "HEAVY"), "uv_meter": ("UV 7", "HIGH"), "anemometer": ("Bft 3", "Gentle")}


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
