"""The Tonight page (#800): its model and its pictures. The night is the sky plugin's own calculation for a
documentation place (40 N 0 E); the forecast and the passes are invented."""
from __future__ import annotations

import dataclasses
import itertools

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx import tonight_data as D  # noqa: E402
from ttywall.core import astro, skycalc, tonightopts  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import tonightmodel as M  # noqa: E402
from ttywall.render.gfx.tonight import TonightScene, box_picture  # noqa: E402

ALL = ("conditions", "satellites", "space")


def comps(now=D.NOW, **kw):
    return {"conditions": D.cond_view(now, **kw), "satellites": D.sats_view(now), "space": D.space_view(now)}


def model(now=D.NOW, view=None, companions=None, named=ALL, **kw):
    return M.build(view or D.view(now), now, companions=comps(now) if companions is None else companions, named=named,
                   pinned=D.PINNED, **kw)


def scene(w=1920, h=1080, named=ALL, **kw):
    return TonightScene(w, h, fmt="xrgb8888", pinned=D.PINNED, **{n: n for n in named}, **kw)


def draw(view, companions, t=D.NOW, **kw):
    sc = scene(named=tuple(companions), **kw)
    sc.set_data(view)
    sc.set_companions(companions)
    return sc, sc.render(t)


def test_hero_strip_and_pills():
    m = model()
    assert (m.head, m.big, m.line, m.sub) == ("Astronomical darkness in", "2 h 21", "dark 19:01 to 05:27",
                                             "10 h 26 of darkness")
    assert (m.moon.lit, m.moon.event, m.moon.event_text, m.moon.free) == (15, "sets", "21:32", "7 h 55")
    assert m.strip == 'DARK 19:01-05:27   MOON 15% SETS 21:32   CLOUD 5%   SEEING 1.5"   WIND 4 km/h   BEST 19:01-03:00'
    assert [a for a in m.alarms] == [("warn", "Dew likely from 03:00"), ("info", "Kp 6: aurora activity"),
                                     ("info", "ISS 18:41 max 62°")]
    assert m.cond.verdict == "GOOD  19:01 to 03:00  ·  dark, clear, calm, dry" and m.cond.end == "dew, then cloud"
    assert [r.best for r in m.rows] == sorted(r.best for r in m.rows) and any(r.id == "Jupiter" for r in m.rows)


def test_twelve_hours():
    m = model(hour_format="12h")
    assert m.line == "dark 7:01 PM to 5:27 AM" and "SETS 9:32 PM" in m.strip
    assert ("warn", "Dew likely from 3:00 AM") in m.alarms and "7:01 PM to 3:00 AM" in m.cond.verdict
    assert any(t.endswith(" PM") for _, t in m.ticks)


@pytest.mark.parametrize("when,head,big", [
    (D.when(2, 10, 9, 0), "Tonight: astronomical dark from", "19:01"),           # by day
    (D.when(2, 10, 18, 30), "Astronomical darkness in", "31 min"),                # twilight
    (D.when(2, 10, 22, 47), "Dark for another", "6 h 40"),                        # in the night
    (D.when(2, 11, 6, 0), "Darkness is over", "Over"),
])
def test_hero_states(when, head, big):
    m = model(when)
    assert (m.head, m.big) == (head, big)


def test_no_darkness_and_polar_day():
    june = D.when(6, 21, 21, 0)
    nautical = model(june, D.view(june, lat=52.0))
    assert nautical.dark_kind == "nautical" and nautical.head == "Nautical darkness in"
    assert nautical.sub == "No astronomical darkness tonight" and "NAUTICAL DARK" in nautical.strip
    none = model(june, D.view(june, lat=60.0))
    assert not none.dark and none.big == "None" and none.head == "No astronomical darkness tonight"
    assert none.cond.verdict == "no darkness tonight" and not none.rows and "NO DARKNESS" in none.strip
    polar = model(june, D.view(june, lat=75.0))
    assert polar.big == "Day" and polar.levels == ((polar.t0, polar.t1, 0),)


def test_full_moon_and_overcast():
    full = D.when(2, 20, 20, 0)
    m = model(full, companions={"conditions": D.cond_view(full, cloud=90, dew_item=False)}, named=("conditions",))
    assert (m.moon.free, m.moon.free_note) == ("none", "the Moon is up all the dark")
    assert m.cond.verdict.startswith("not tonight: too much cloud") and m.cond.best is None
    assert "BEST" not in m.strip and not m.alarms                      # no colour without a threshold of the source


def test_good_stretches_that_are_over():
    """At night the best stretch is one still ahead; when none is left the lane says so and the strip names none."""
    now = D.when(2, 11, 1, 30)
    cast = D.cond_view(now)
    hour = D.when(2, 10, 20, 0)
    facts = {**cast.facts, "good": [{"start": hour, "end": hour + 5 * 3600}, {"start": hour + 7 * 3600, "end": hour + 9 * 3600}]}
    m = model(now, companions={"conditions": dataclasses.replace(cast, facts=facts)}, named=("conditions",))
    assert m.cond.verdict.startswith("GOOD  03:00 to 05:00") and "BEST 03:00-05:00" in m.strip
    late = D.when(2, 11, 5, 10)
    m = model(late, companions={"conditions": dataclasses.replace(cast, facts=facts)}, named=("conditions",))
    assert m.cond.past and m.cond.verdict.startswith("WAS GOOD  20:00 to 01:00") and "BEST" not in m.strip


def test_conditions_rows_seeing_or_jet_stream():
    assert [r[0] for r in model().cond.rows] == ["Cloud", "Seeing", "Transparency", "Wind", "Dew margin"]
    without = model(companions={"conditions": D.cond_view(seeing=False)}, named=("conditions",))
    assert [r[0] for r in without.cond.rows] == ["Cloud", "Jet stream", "Wind", "Dew margin"]
    dew = model().cond.rows[-1][2]
    assert [c.text for c in dew if c.warn] == ["0.9", "0.8", "0.7", "0.7", "0.9"]


def test_old_missing_and_not_named_forecast():
    old = model(companions={"conditions": D.cond_view(age=15 * 3600, state=SourceState.STALE)}, named=("conditions",))
    assert old.cond.old and old.cond.verdict.startswith("old forecast (15 h old)") and "BEST" not in old.strip
    missing = model(companions={"conditions": None}, named=("conditions",))
    assert missing.cond.state == "missing" and "no source" in missing.cond.note
    assert model(companions={}, named=()).cond.state == "none"


def test_no_position_stale_and_wrong_source():
    lost = D.view(facts={}, state=SourceState.FAILED, error="set the 'location' secret ('lat,lon' or a grid square)")
    assert model(view=lost).reason == "the sky source has no position: set its 'location' secret"
    stale = D.view(state=SourceState.STALE)
    assert not model(view=stale).reason and not model(view=stale).live
    later = M.build(stale, D.when(2, 12, 16, 0))
    assert later.reason == "the sky data is from an earlier night"
    assert M.build(None, D.NOW).reason == "there is no source with this id"
    assert M.build(D.view(facts={"night_start": D.NOW}), D.NOW).reason == "this is not a sky source"


def test_chart_agrees_with_the_header_times():
    """The curves, the steps behind them and the times in words come from one night (acceptance)."""
    m = model()
    at = dict((k, t) for k, t, _ in m.events)
    for key, alt in (("sunset", astro.SUNRISE_ALT), ("astro_end", astro.ASTRONOMICAL_ALT),
                     ("astro_start", astro.ASTRONOMICAL_ALT), ("sunrise", astro.SUNRISE_ALT)):
        assert abs(astro.sun_altitude(D.LAT, D.LON, astro.sun_point(at[key])) - alt) < 0.1, key
    night = next(s for s in m.levels if s[2] == 4)
    assert (night[0], night[1]) == m.dark[0] == (at["astro_end"], at["astro_start"])
    moon = next(s for s in m.series if s.kind == "moon")
    assert abs(moon.at(D.sky_facts()["moonset"])) < 1.5
    assert abs(moon.at(D.NOW) - skycalc.moon_altaz(D.LAT, D.LON, D.NOW)[0]) < 1.0
    for row in m.rows:
        s = next((s for s in m.series if s.id == row.id), None)
        if s is not None:
            assert abs(s.at(row.best) - row.alt) <= 1.5, row.id
    for s in m.series:                                  # every curve covers the whole axis
        assert s.t0 <= m.t0 + 600 and s.t0 + s.step * (len(s.alt) - 1) >= m.t1 - 600


@pytest.mark.parametrize("now,lat", [(D.NOW, D.LAT), (D.when(2, 20, 20, 0), D.LAT), (D.when(6, 21, 21, 0), 52.0),
                                     (D.when(6, 21, 21, 0), 75.0), (D.when(11, 5, 17, 0), D.LAT)])
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
def test_no_label_over_another(now, lat, size):
    sc = scene(*size)
    sc.set_data(D.view(now, lat=lat))
    sc.set_companions(comps(now))
    sc.render(now)
    assert len(sc.labels) >= 4
    for (a, x), (b, y) in itertools.combinations(sc.labels, 2):
        assert not (x[0] < y[2] and x[2] > y[0] and x[1] < y[3] and x[3] > y[1]), (a, b)


def test_parts_redraw_and_night_look():
    sc, first = draw(D.view(), comps())
    assert sc.exact and first.size == (1920, 1080)
    drawn = dict(sc.drawn)
    sc.set_data(D.view())                               # a publish with the same values
    assert sc.render(D.NOW + 1) is first and sc.drawn == drawn
    sc.render(D.NOW + 61)                               # a minute: the hero and the now line, not the table
    assert sc.drawn["chart"] == 2 and sc.drawn["targets"] == 1
    sc.night = True
    red = sc.render(D.NOW + 62)
    assert sc.drawn["chart"] == 3 and ImageChops.difference(red, first).getbbox()


@pytest.mark.parametrize("companions", [{}, {"conditions": None}])
def test_without_a_forecast(companions):
    sc, img = draw(D.view(), companions)
    assert img.getbbox() and ("conditions" in sc.drawn) == ("conditions" in companions)


def test_box():
    m = model(companions={}, named=())
    for size in ((960, 540), (480, 270), (1200, 400), (200, 100), (1, 1)):
        assert box_picture(m, *size).size == size
    assert box_picture(M.build(None, D.NOW), 960, 540).size == (960, 540)


def test_options():
    o = tonightopts.normalise({"source": "sky", "pinned": ["M 42"], "tz": "inherit"}, "Europe/Berlin")
    assert (o["pinned"], o["tz"], o["server_tz"], o["conditions"]) == (("M 42",), "", "Europe/Berlin", "")
    assert tonightopts.normalise({"source": "s", "pinned": ["M 42", "M  42"]})["pinned"] == ("M 42",)
    for bad in ({}, {"source": "s", "pinned": ["a"] * 6}, {"source": "s", "conditions": 3},
                {"source": "s", "hour_format": "13h"}):
        with pytest.raises(ValueError):
            tonightopts.normalise(bad)


JUNE, FULL, NIGHT = D.when(6, 21, 21, 0), D.when(2, 20, 20, 0), D.when(2, 10, 22, 47)
STATES = {
    "daytime": lambda: (D.NOW, D.view(), comps()),
    "twilight": lambda: (D.when(2, 10, 18, 30), D.view(D.when(2, 10, 18, 30)), comps(D.when(2, 10, 18, 30))),
    "night": lambda: (NIGHT, D.view(NIGHT), comps(NIGHT)),
    "nautical-only": lambda: (JUNE, D.view(JUNE, lat=52.0), {"conditions": D.cond_view(JUNE, seeing=False, start=20)}),
    "no-darkness": lambda: (JUNE, D.view(JUNE, lat=60.0), {"conditions": D.cond_view(JUNE, start=20)}),
    "polar-day": lambda: (JUNE, D.view(JUNE, lat=75.0), {}),
    "full-moon-overcast": lambda: (FULL, D.view(FULL), {"conditions": D.cond_view(FULL, cloud=90)}),
    "no-conditions": lambda: (D.NOW, D.view(), {}),
    "old-forecast": lambda: (D.NOW, D.view(), comps(age=15 * 3600, state=SourceState.STALE)),
    "stale-source": lambda: (D.NOW, D.view(state=SourceState.STALE), comps()),
    "no-position": lambda: (D.NOW, D.view(facts={}, state=SourceState.FAILED, error="set the 'location' secret"), {}),
}


@pytest.mark.parametrize("name", list(STATES))
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
def test_every_state_draws(name, size, caplog):
    now, view, companions = STATES[name]()
    for hour_format in ("24h", "12h"):
        sc = scene(*size, named=tuple(companions), hour_format=hour_format)
        sc.set_data(view)
        sc.set_companions(companions)
        assert sc.render(now).size == size
    assert not [r for r in caplog.records if "failed" in r.getMessage()]


def test_box_widget():
    from ttywall.plugins.base import PixelEnv
    from ttywall.plugins.sky import SkyPlugin

    w = SkyPlugin.widgets["tonight"]({})
    token = w.pixel_state(D.view(), PixelEnv(source="sky"), D.NOW)
    assert token.big == "2 h 21" and w.render_pixels(D.view(), PixelEnv(), 640, 360, D.NOW).size == (640, 360)
    assert SkyPlugin.widgets["tonight"]({"pixels": "off"}).pixel_state(D.view(), PixelEnv(), D.NOW) is None
    assert w.pixel_state(D.view(facts={}), PixelEnv(), D.NOW) is None
