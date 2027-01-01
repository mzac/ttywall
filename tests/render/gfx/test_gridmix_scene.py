"""The Grid now page (#809): the model (``render/gridmixmodel.py``), the scene and the box picture in every state.
Synthetic data only."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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


def draw_at(view, now):
    s = make_scene("gridmix", 1920, 1080, fmt="rgb565", **D.OPTIONS)
    s.set_data(view)
    s.render(now)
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


def test_wind_and_solar_can_be_more_than_the_load():
    m = build(D.view(load_mw=20000.0), hero="wind_solar")
    assert m.hero.value == "178" and m.hero.bar_end == pytest.approx(1.0)


def test_a_load_forecast_alone_ends_the_chart_tonight():
    view = D.view()
    for k in ("wind", "solar", "renewable"):
        del view.series[f"forecast.{k}"]
    m = build(view)
    assert m.t1 == m.mid and m.load_ahead and m.tomorrow == M.Tomorrow()
    assert m.windows[0].so_far and not build().windows[0].so_far
    assert m.notes[-1] == "forecast covers the load only"


def _boxes(monkeypatch) -> list[tuple[str, float, float, float]]:
    """(words, left, right, baseline) of every text, in the units of the page."""
    seen = []
    real = wx.C.text

    def text(c, x, y, s, size, *a, anchor="ls", bold=False, **k):
        w = c.tw(s, size, bold)
        left = x - (w if anchor[0] == "r" else w / 2 if anchor[0] == "m" else 0)
        seen.append((s, left, left + w, y))
        return real(c, x, y, s, size, *a, anchor=anchor, bold=bold, **k)

    monkeypatch.setattr(wx.C, "text", text)
    return seen


def test_greenest_hours_next_to_each_other_keep_their_words_apart(monkeypatch):
    view = D.view()
    mid = D.DAY + 86400
    view.series["forecast.renewable"] = Series("forecast.renewable", "%", tuple(
        (t, 95 - abs(t - mid) / 3600) for t, _ in view.series["forecast.wind"].points))
    seen = _boxes(monkeypatch)
    draw(view)
    a, b = (s for s in seen if s[0].startswith("greenest "))
    assert "20–24" in a[0] and "00–04" in b[0] and a[2] < b[1]


def test_big_numbers_stay_on_their_cards(monkeypatch):
    view = D.view()
    for k, s in list(view.series.items()):
        if s.unit == "MW":
            view.series[k] = Series(k, "MW", tuple((t, v * 6.3) for t, v in s.points))
    for f in view.facts["mix"]:
        f["mw"] *= 6.3
    view.facts["load_mw"] *= 6.3
    seen = _boxes(monkeypatch)
    draw(view)
    assert any("at most" in s for s, *_ in seen)
    for s, left, right, y in seen:
        if y > G.ROW_Y and y < 1040 and left > 1284:
            assert right <= 1880, s
    low = sorted(s for s in seen if s[3] == 124 + 608)
    assert len(low) == 4 and max(s[2] for s in low) <= 552


def local(day: int, hour: int, minute: int = 17) -> float:
    return datetime(2027, 4, day, hour, minute, tzinfo=ZoneInfo("America/Toronto")).timestamp()


@pytest.mark.parametrize("now", [local(16, 0), local(16, 12), local(16, 2), local(16, 23)])
def test_without_any_forecast_the_chart_is_the_last_24_hours(now):
    m = M.build(D.quebec(now), now, D.OPTIONS)
    assert m.t1 - m.t0 == 86400 and m.t1 == (now - 3 * 3600) // 3600 * 3600 and m.t0 < m.mid <= m.t1
    for _, past, ahead in m.stack:
        assert past[0][0] == m.t0 and not ahead
    assert m.stack[0][1][-1][0] == m.t1                       # full to the right edge
    assert m.lane == () and m.windows == (None, None) and m.tomorrow == M.Tomorrow() and "GREENEST" not in m.strip
    assert m.recent.hours == 24 and m.recent.without == "without thermal, published later"
    assert m.notes[-1] == "the provider publishes no forecast"


def test_the_last_24_hours_card():
    now = local(16, 0)
    r = M.build(D.quebec(now), now, D.OPTIONS).recent
    assert r.high == ("31.6", "yesterday 21:00") and r.low == ("29.1", "14 Apr 22:00")
    assert r.wind == ("1.4", "yesterday 21:00")
    assert M.build(D.quebec(now), now, {**D.OPTIONS, "hour_format": "12h"}).recent.high[1] == "yesterday 9:00 PM"


def test_a_source_that_is_late_is_not_zero():
    now = local(16, 12)
    m = M.build(D.quebec(now), now, D.OPTIONS)
    assert m.hero.bottom == (("Fossil", "---", "not published yet"),)
    assert m.hero.without == "without thermal, published later" and "RENEWABLE 100% WITHOUT THERMAL" in m.strip
    assert [(r.name, r.value, r.late) for r in m.mix][-1] == ("Thermal", "---", True)
    there = M.build(D.quebec(now, late=0), now, D.OPTIONS)
    assert there.hero.bottom == (("Fossil", "0.00", "GW"),) and not there.hero.without
    assert not any(r.late for r in there.mix) and "WITHOUT" not in there.strip and not there.recent.without


def test_a_missing_big_source_says_so_for_every_provider():
    facts = D.view().facts
    mix = [m for m in facts["mix"] if m["key"] != "solar"]
    m = build(D.view(mix=mix, missing=[{"key": "solar"}]))
    assert m.hero.solar == "---" and m.hero.without == "without solar, published later"
    assert m.recent is None and m.windows[1] is not None           # the approved layout stays
    m = build(D.view(mix=[m for m in facts["mix"] if m["key"] != "coal"], missing=[{"key": "coal"}]))
    assert m.hero.bottom[1][1:] == ("---", "not published yet")
    assert not m.hero.without                                      # a share of the load does not need coal


def test_what_wind_and_solar_alone_leave_out():
    mix = [m for m in D.view().facts["mix"] if m["key"] != "hydro"]
    v = D.view(mix=mix, missing=[{"key": "hydro"}])
    assert build(v).hero.without == "without hydro, published later"
    assert not build(v, hero="wind_solar").hero.without             # of the load: hydro is not part of it


def test_the_chart_uses_the_providers_name():
    now = local(16, 0)
    names = [s.name for s in G.curve_of(M.build(D.quebec(now), now, D.OPTIONS)).series]
    assert "Thermal" in names and "Gas" not in names
    assert "Gas" in [s.name for s in G.curve_of(build()).series]


def test_every_word_of_the_page_without_a_forecast(monkeypatch):
    seen = words(monkeypatch)
    now = local(16, 0)
    draw_at(D.quebec(now), now)
    for word in ("LAST 24 HOURS", "HIGHEST GENERATION", "LOWEST GENERATION", "WIND PEAK", "Other renewables",
                 "Thermal", "not published yet", "without thermal, published later", "YESTERDAY"):
        assert word in seen, word
    assert not any("GREENEST" in s or "TOMORROW" in s or s == "Other rene…" for s in seen)


def test_the_pictures_without_a_forecast():
    now = local(16, 0)
    assert set(draw_at(D.quebec(now), now).drawn) == {"header", "hero", "day", "mix", "recent", "footer"}
    assert G.box_picture(M.build(D.quebec(now), now, D.OPTIONS), 960, 540).size == (960, 540)
