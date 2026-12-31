"""The tide and surf page (#786): the model (``render/tidesmodel.py``), the scene and the box picture in every state.
Synthetic data only."""
from __future__ import annotations

import dataclasses
from datetime import datetime, timezone

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import tides_data as D  # noqa: E402
from ttywall.core.state import Item, Severity, SourceState  # noqa: E402
from ttywall.plugins.tides import CHS_NOTICE  # noqa: E402
from ttywall.render import tidesmodel as M  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import tides as G  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

UTC = timezone.utc


def build(now=D.NOW, view=None, companions=None, **o):
    return M.build(view or D.view(now), now, {**D.OPTIONS, **o},
                   D.companions(now) if companions is None else companions)


def scene(now, options, view, companions, w=1280, h=720):
    s = make_scene("tides", w, h, fmt="rgb565", **options)
    s.set_data(view)
    s.set_companions(companions)
    return s


def words(monkeypatch) -> list[str]:
    seen: list[str] = []
    text, caps = wx.C.text, wx.C.caps
    monkeypatch.setattr(wx.C, "text", lambda c, x, y, s, *a, **k: (seen.append(s), text(c, x, y, s, *a, **k))[1])
    monkeypatch.setattr(wx.C, "caps", lambda c, x, y, s, *a, **k: (seen.append(s.upper()), caps(c, x, y, s, *a, **k))[1])
    mono = wx.C.mono
    monkeypatch.setattr(wx.C, "mono", lambda c, x, y, s, *a, **k: (seen.append(s), mono(c, x, y, s, *a, **k))[1])
    return seen


def test_the_approved_afternoon():
    m = build()
    assert (m.hero.word, m.hero.next_word, m.hero.countdown, m.hero.at) == ("FALLING", "Low tide in", "1 h 18", "at 3:45 PM")
    assert m.hero.then.startswith("then high  9:50 PM")
    assert (m.surf.swell, m.surf.period, m.surf.from_word, m.surf.word) == ("1.4", "13 s", "from WNW", "OFFSHORE")
    assert (m.water.temp, m.water.unit, m.moon.tides) == ("17", "°C", "NEAP TIDES")
    assert (m.day.rise, m.day.sset) == ("4:44 AM", "7:21 PM")
    assert [d.label for d in m.week][:2] == ["Today", "Thu 25"] and len(m.week) == 7
    assert "FALLING  LOW 3:45 PM 0.6 m" in m.strip and "WIND 8 kn E OFFSHORE" in m.strip and not m.pills
    hash(m)


def test_units_switch_everywhere():
    m = build(units="imperial", wind_unit="mph")
    assert m.unit == "ft" and m.water.unit == "°F" and m.surf.wind_unit == "mph" and m.surf.wind == "9"
    assert "ft" in m.strip and " m " not in m.strip and m.week[0].unit == "ft" and m.week[0].value == "4.6"
    assert build(view=D.view(imperial=True)).unit == "ft"                       # inherit: the source's
    assert build(view=D.view(imperial=True), units="metric").hero.height == build().hero.height
    assert M.height_text(10.4, "ft") == "10" and M.height_text(9.94, "ft") == "9.9" and M.height_text(10.4, "m") == "10.4"


def test_24h_and_the_station_zone():
    m = build(hour_format="24h")
    assert m.hero.at == "at 15:45" and m.day.rise == "04:44" and "PM" not in m.strip
    halifax = build(view=D.view(tz="America/Halifax"))
    assert halifax.tz == "America/Halifax"
    assert build(view=D.view(tz="America/Halifax"), tz="UTC").tz == "UTC"


def test_without_a_beach_direction_no_shore_word():
    comps = {"marine": D.marine_view(facing=None), "weather": D.weather_view()}
    m = build(companions=comps)
    assert m.surf.word == "" and m.surf.facing is None and "SHORE" not in m.strip
    assert build(companions=comps, beach_facing=90).surf.word == "ONSHORE"      # the page's own wins


def test_slack_water_and_the_countdown_under_an_hour():
    low = next(e for e in D.view().facts["events"] if e["t"] > D.NOW)["t"]
    assert build(low - 300).hero.word == "LOW WATER" and build(low - 300).hero.arrow == 0
    assert build(low - 2580).hero.countdown == "43 min"


def test_tide_only():
    m = build(companions={}, marine="", weather="")
    assert m.surf is None and m.water is None and m.week[0].note.endswith("AM")
    names = [p[0] for p in scene(D.NOW, {**D.OPTIONS, "marine": "", "weather": ""}, D.view(), {}).parts(m)]
    assert names == ["header", "hero", "curve", "day", "moon", "week", "footer"]


def test_stale_companions_are_greyed_and_then_removed():
    old = {"marine": D.marine_view(state=SourceState.STALE, last_ok=D.NOW - 3600), "weather": D.weather_view()}
    m = build(companions=old)
    assert (m.surf.swell, m.surf.stale, m.water.stale) == ("1.4", "1:27 PM", "1:27 PM")
    gone = {"marine": D.marine_view(state=SourceState.FAILED, last_ok=D.NOW - 7 * 3600),
            "weather": D.weather_view(state=SourceState.STALE, last_ok=D.NOW - 7 * 3600)}
    m = build(companions=gone)
    assert m.surf.swell == "-" and m.surf.reason and m.surf.wind == "-" and m.surf.wind_reason and m.water.temp == "-"
    assert m.hero.countdown == "1 h 18"                                        # the tide is not affected
    m = build(companions={"marine": None, "weather": None})
    assert m.surf.reason == m.surf.wind_reason == "source not found"


def test_a_missing_value_is_a_dash_and_never_zero():
    marine = D.marine_view()
    del marine.facts["water_temp"]
    m = build(companions={"marine": marine, "weather": D.weather_view(wind=(None, None, None))})
    assert m.water.temp == "-" and m.water.note == "no water temperature for this place" and m.surf.wind == "-"
    empty = build(companions={"marine": D.marine_view(no_data=True)}, weather="")
    assert empty.surf.reason == "no marine data for this place"


def test_no_tide_data():
    for view, reason in ((None, "source not found"), (dataclasses.replace(D.view(), facts={"other": 1}),
                                                      "not a tides source")):
        m = M.build(view, D.NOW, D.OPTIONS, D.companions())
        assert m.hero is None and m.reason == reason and reason in m.strip
    failed = D.view(state=SourceState.FAILED)
    failed = dataclasses.replace(failed, facts={}, status=dataclasses.replace(failed.status, last_error="NOAA answered HTTP 500"))
    assert M.build(failed, D.NOW, D.OPTIONS).reason == "NOAA answered HTTP 500"
    over = build(D.NOW + 20 * 86400, view=D.view(D.NOW))
    assert over.hero is None and over.reason == "no predictions for now"


def test_the_saved_table_says_its_age_and_warns_only_when_it_ends():
    m = build(view=D.view(fetched=D.NOW - 3 * 86400, state=SourceState.FRESH))
    assert "predictions fetched 3 d ago" in m.info and not m.pills
    short = build(view=D.view(days=2))
    assert ("warn", "tide table ends soon") in short.pills


def test_pills_only_with_items():
    alert = Item("alert/a", "High Surf Warning", Severity.CRIT, "until 6 PM", labels={"kind": "alert"})
    flag = Item("high_water", "High water Example Bay", Severity.INFO, "2.1 m at Thu 10:21 AM",
                labels={"kind": "high_water"})
    m = build(view=D.view(items=(flag,)), companions={"marine": D.marine_view(items=(alert,)),
                                                       "weather": D.weather_view()})
    assert m.pills == (("crit", "High Surf Warning"), ("info", "high water 2.1 m at Thu 10:21 AM"))
    assert m.surf.level == "crit" and m.surf.badge == "High Surf Warning"
    off = build(view=D.view(items=(flag,)), companions={"marine": D.marine_view(items=(alert,))}, alerts=False)
    assert not off.pills and off.surf.level == "ok"


def test_the_warning_picture_has_a_stale_water_temperature():
    now, o, view, comps = D.warning()
    m = M.build(view, now, o, comps)
    assert m.water.stale == "5:40 AM" and m.water.note == "buoy not reporting"
    assert ("unknown", "water temp stale") in m.pills and m.surf.swell == "14"


@pytest.mark.parametrize("provider,word", [("noaa", "Tides: NOAA CO-OPS"), ("model", "model estimate"),
                                           ("chs", "Canadian Hydrographic Service")])
def test_credits_disclaimer_and_estimate_are_always_drawn(monkeypatch, provider, word):
    seen = words(monkeypatch)
    over = {"notice": CHS_NOTICE.format(user="Example")} if provider == "chs" else {}
    comps = D.companions()
    comps["marine"].facts["credit"] = "Open-Meteo.com (CC BY 4.0), NOAA NDBC, NWS"
    scene(D.NOW, D.OPTIONS, D.view(provider=provider, **over), comps).render(D.NOW)
    text = " ".join(seen)
    assert word in text and M.DISCLAIMER in text and "Waves: Open-Meteo.com" in text
    assert ("MODEL ESTIMATE" in text) == (provider == "model")
    assert ("Department of Fisheries and Oceans" in text) == (provider == "chs")
    assert "no alarms" not in text.lower() and "NO ALARMS" not in text
    assert "36.0" not in text and "36 N" not in text


def test_a_quiet_minute_draws_only_the_header_and_hero():
    s = scene(D.NOW, D.OPTIONS, D.view(), D.companions())
    s.render(D.NOW)
    before = dict(s.drawn)
    assert set(before) == {"header", "hero", "curve", "surf", "water", "day", "moon", "week", "footer"}
    s.render(D.NOW + 60)
    assert {k for k, v in s.drawn.items() if v != before[k]} == {"header", "hero"}
    s.render(D.NOW + 180)                                        # 14:30: the "now" line moves
    assert s.drawn["curve"] == 2 and s.drawn["week"] == 1


def test_no_labels_overlap_for_any_shape_of_tide(monkeypatch):
    found: list = []
    real = G.seascape

    def spy(*a, **k):
        boxes = real(*a, **k)
        found.append(boxes)
        return boxes

    monkeypatch.setattr(G, "seascape", spy)
    flat = D.view(curve=lambda t: 1.0)                          # no high and no low in the window
    for view, now in ((D.view(), D.NOW), (D.view(curve=D.diurnal), D.NOW), (D.view(lat=80.0), D.NOW), (flat, D.NOW),
                      (D.view(datetime(2026, 3, 8, 12, tzinfo=UTC).timestamp(), tz="America/Halifax"),
                       datetime(2026, 3, 8, 12, tzinfo=UTC).timestamp())):       # the clocks go forward
        for hours in (24, 36, 48):
            scene(now, {**D.OPTIONS, "hours": hours}, view, D.companions(now)).render(now)
    assert len(found) == 12                                     # the flat "tide" has no table of events: no data
    for boxes in found:
        for i, a in enumerate(boxes):
            assert not G._overlaps(a, boxes[i + 1:])


def test_polar_day_and_night():
    day = build(view=D.view(lat=80.0))
    assert day.day.reason == "the sun does not set today" and day.day.rise == "-" and day.day.day == (0.0, 1.0)
    night = build(view=D.view(datetime(2026, 12, 21, 12, tzinfo=UTC).timestamp(), lat=80.0),
                  companions={}, marine="", weather="")
    assert night.day.sset == "-"


def test_the_week_has_daylight_on_the_first_day_of_a_polar_day_and_in_a_far_zone():
    v = D.view()
    v.facts["sun"][1]["sunset"] = None                          # the sun rises and stays up
    assert build(view=v).week[0].daylight == (pytest.approx(4.75 / 24, abs=0.02), 1.0)
    far = build(view=D.view(tz="Pacific/Honolulu"), tz="Pacific/Kiritimati")
    assert all(0 <= a <= 1 and 0 <= b <= 1 for a, b in (d.daylight for d in far.week))


def test_the_now_line_does_not_strike_through_an_hour(monkeypatch):
    seen = words(monkeypatch)
    noon = D.NOW - 147 * 60
    scene(noon, D.OPTIONS, D.view(noon), D.companions(noon)).render(noon)
    assert seen.count("NOON") == 1                              # tomorrow's only


@pytest.mark.parametrize("case", ["page", "night", "warning"])
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (640, 360)])
def test_the_pictures_draw(case, size):
    now, o, view, comps = getattr(D, case)()
    s = scene(now, o, view, comps, *size)
    assert s.render(now).size == size


@pytest.mark.parametrize("view", [D.view(), D.view(provider="model"), None])
def test_box_picture(view):
    m = M.build(view, D.NOW, D.OPTIONS)
    for size in ((960, 540), (480, 270), (1200, 400), (1, 1)):
        assert G.box_picture(m, *size).size == size
