"""The Grid now page (#809): the model (``render/gridmixmodel.py``), the scene and the box picture in every state.
Synthetic data only."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import gridmix_data as D  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugin_api import Series  # noqa: E402
from ttywall.render import gridmixmodel as M  # noqa: E402
from ttywall.render.gfx import gridmix as G  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def build(view=None, now=D.NOW, **o):
    return M.build(D.view(now) if view is None else view, now, {**D.OPTIONS, **o})


def words(monkeypatch) -> list[str]:
    seen: list[str] = []
    for name in ("text", "caps", "mono"):
        real = getattr(wx.C, name)
        monkeypatch.setattr(wx.C, name, lambda c, x, y, s, *a, _real=real, _up=name == "caps", **k:
                            (seen.append(s.upper() if _up else s), _real(c, x, y, s, *a, **k))[1])
    return seen


def draw(view, w=1280, h=720, **o):
    s = make_scene("gridmix", w, h, fmt="rgb565", **{**D.OPTIONS, **o})
    s.set_data(view)
    assert s.render(D.NOW).size == (w, h)
    return s


def test_the_approved_page():
    m = build()
    assert (m.hero.value, m.hero.share_of, m.hero.right, m.unit, m.title) == ("71", "share of load", "gas and coal",
                                                                             "GW", "Grid now")
    assert [k for k, _, _ in m.stack] == ["biomass", "hydro", "wind", "solar", "gas", "coal"]     # fossil on top
    forecast = {k: bool(ahead) for k, _, ahead in m.stack}
    assert forecast == {"biomass": True, "hydro": True, "wind": True, "solar": True, "gas": False, "coal": False}
    held = dict((k, ahead) for k, _, ahead in m.stack)["hydro"]
    assert len({v for _, v in held}) == 1
    assert [r.name for r in m.mix] == ["Solar", "Wind", "Gas", "Coal", "Biomass", "Hydro"]
    assert [w.hours for w in m.windows] == ["12–16", "13–17"] and len(m.lane) == 48
    assert m.tomorrow.wind > m.tomorrow.today_wind and m.tomorrow.solar < m.tomorrow.today_solar
    assert m.info == "Westmark  ·  whole zone  ·  15-minute values  ·  15 min ago" and m.live and not m.pills
    assert "GREENEST TODAY 12-16" in m.strip and "LOAD 62.4 GW" in m.strip
    hash(m)


def test_12h_and_the_hero_options():
    m = build(hour_format="12h")
    assert [w.hours for w in m.windows] == ["12–4 PM", "1–5 PM"]
    m = build(hero="wind_solar")
    assert int(m.hero.value) < 71 and [k for k, _ in m.hero.bar] == ["wind", "solar"] and "WIND+SOLAR" in m.strip
    assert build(hero="carbon").hero.mode == "renewable"           # this provider gives no carbon intensity
    m = build(D.shares(), hero="carbon")
    assert m.hero.mode == "carbon" and "g/kWh" in m.strip


def test_the_stack_order():
    assert [k for k, _, _ in build(stack=("gas", "coal")).stack][:2] == ["gas", "coal"]


def test_shares_only_provider():
    m = build(D.shares())
    assert m.unit == "%" and m.measure == "carbon" and not m.load and all(r.value == "" for r in m.mix)
    assert m.tomorrow.share is None and m.tomorrow.carbon and m.windows[1].value < 150
    assert G.curve_of(m).vmax == 100 and m.tz == "Europe/London"
    assert "LOAD" not in m.strip


def test_without_a_forecast_the_day_ends_tonight():
    m = build(D.view(forecast=False))
    assert m.t1 - m.t0 == 86400 and m.windows[1] is None and m.tomorrow == M.Tomorrow()
    assert m.notes[-1] == "no forecast at the moment"


def test_the_forecast_share_is_worked_out_when_the_provider_sends_none():
    view = D.view()
    del view.series["forecast.renewable"]
    m = build(view)
    assert m.windows[1].hours == build().windows[1].hours


def test_old_data_is_marked_and_says_why():
    m = build(D.stale())
    assert m.old and not m.live and m.live_word == "Stale"
    assert m.pills == (("unknown", "Energy-Charts answered HTTP 503"),) and "GREENEST" not in m.strip
    late = build(D.view(D.NOW + 7 * 3600, state=SourceState.FRESH), now=D.NOW + 7 * 3600)
    assert late.old and late.pills == (("unknown", "no new values for 7 h"),)


def test_nothing_to_show():
    assert M.build(None, D.NOW, D.OPTIONS).reason == "source not found"
    view = D.view()
    view.facts.clear()
    assert build(view).reason == "waiting for data"
    view.facts["other"] = 1
    assert build(view).reason == "not a grid mix source"


def test_a_clock_change_day_has_23_hours():
    now = datetime(2027, 3, 28, 12, tzinfo=timezone.utc).timestamp()
    view = D.view(now, tz="Europe/Berlin", at=int(now))
    view.series["day.wind"] = Series("day.wind", "MW", ((now - 3600, 1000.0), (now, 1000.0)))
    m = build(view, now=now)
    assert (m.mid - m.t0) / 3600 == 23


def test_every_word_of_the_page(monkeypatch):
    seen = words(monkeypatch)
    draw(D.view())
    for word in ("RENEWABLE NOW", "Solar", "Wind", "Load", "Gas", "Coal", "Hydro", "Biomass", "Load forecast",
                 "Solar forecast", "Wind forecast", "TODAY", "TOMORROW", "NOW", "greenest 12–16  ·  70 %",
                 "renewable expected"):
        assert word in seen or word.upper() in seen, word
    assert any(s.startswith("Energy-Charts.info, CC BY 4.0") for s in seen)


@pytest.mark.parametrize("view", [D.view(), D.stale(), D.shares(), D.view(forecast=False), None])
def test_the_pictures_draw(view):
    for w, h in ((1920, 1080), (1280, 720), (640, 360), (800, 1280)):
        draw(view, w, h)


def test_only_what_changed_is_drawn_again():
    s = draw(D.view())
    before = dict(s.drawn)
    assert set(before) == {"header", "hero", "day", "mix", "greenest", "tomorrow", "footer"}
    s.render(D.NOW + 60)
    assert {k for k, v in s.drawn.items() if v != before[k]} == {"header"}


@pytest.mark.parametrize("view", [D.view(), D.shares(), D.stale()])
def test_box_picture(view):
    m = build(view)
    for size in ((960, 540), (480, 270), (1200, 400), (1, 1)):
        assert G.box_picture(m, *size).size == size
