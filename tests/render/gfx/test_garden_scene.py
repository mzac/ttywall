"""The Field and garden page (#817): the model (``render/gardenmodel.py``) and the scene in every state. Synthetic data
only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import garden_data as D  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.render import gardenmodel as M  # noqa: E402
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
    s = make_scene("garden", w, h, fmt="rgb565", **{**D.OPTIONS, **o})
    s.set_data(view)
    assert s.render(D.NOW).size == (w, h)
    return s


def test_the_approved_page(monkeypatch):
    m = build()
    assert [(x.temp, x.moisture, x.word, x.moisture_sensor) for x in m.layers] == [
        (14.2, 13.0, "dry", False), (15.8, 16.0, "moist", True), (13.1, 24.0, "moist", False),
        (11.4, 32.0, "wet", False)]
    assert (m.night.word, m.night.low, m.night.low_when, m.night.ground_low) == ("NO FROST", 4.0, "05:00", 2.0)
    assert (m.water.sentence, m.water.next_rain) == ("7 days: 17 mm short", "next rain: tomorrow 21:00")
    assert (m.gdd.total, m.gdd.lead_words, m.gdd.since) == (412.0, "9 days ahead of last year", "1 March")
    assert m.info == "Example Allotments  ·  weather model, read 17:00  ·  1 probe value" and m.live and not m.pills
    assert "DRY AND CALM 17-21" in m.strip and "FROST TONIGHT NO  LOW 4°C" in m.strip
    hash(m)
    seen = words(monkeypatch)
    draw(D.view())
    for word in ("NO FROST", "17", "SHORT", "412", "9 days ahead of last year", "dry", "wet", "17–21",
                 "water: your probe", "past your 10 mm mark", "at the ground about 2 °C"):
        assert word in seen, word
    footer = next(s for s in seen if "not for your bed" in s)
    assert footer.startswith("Weather data by Open-Meteo.com, CC BY 4.0")


def test_frost_is_said_with_a_shape_and_a_word(monkeypatch):
    view = D.frosty()
    m = build(view)
    assert m.night.word == "FROST LIKELY" and m.pills == (("warn", "Frost tonight"),)
    seen = words(monkeypatch)
    draw(view)
    assert "FROST LIKELY" in seen and "−1" in seen


def test_no_thresholds_no_words():
    m = build(D.view(dry_below=None, wet_above=None, water_deficit=None))
    assert all(not x.word for x in m.layers) and m.water.deficit is None


def test_a_stale_source_shows_nothing_as_current(monkeypatch):
    m = build(D.stale())
    assert not m.live and m.live_word == "Failed" and m.pills == (("unknown", "data is old"),)
    assert m.air is None and all(x.temp is None and x.moisture is None for x in m.layers) and not m.hours
    assert m.night.low is None and m.water.balance == -17.0 and m.gdd.total == 412.0
    seen = words(monkeypatch)
    draw(D.stale())
    assert "NOT KNOWN" in seen and "NO FROST" not in seen and "No current forecast hours" in seen


@pytest.mark.parametrize("view,reason", [(None, "source not found"),
                                         (SourceView("x", (), {"a": 1}, SourceStatus(state=SourceState.FRESH), D.NOW),
                                          "not a garden source")])
def test_nothing_to_show(view, reason, monkeypatch):
    m = M.build(view, D.NOW, D.OPTIONS)
    assert m.reason == reason and not m.layers
    draw(view)


def test_missing_values_are_never_zero(monkeypatch):
    view = D.view()
    facts = {**view.facts, "layers": [{**x, "temp": None, "moisture": None} for x in view.facts["layers"]],
             "air": None, "gdd": {**view.facts["gdd"], "total": None, "this": [], "error": "the archive is away"}}
    seen = words(monkeypatch)
    draw(SourceView("garden", (), facts, view.status, D.NOW))
    assert "the archive is away" in seen and "0.0" not in seen


@pytest.mark.parametrize("view", [D.view(), D.stale(), D.frosty(), D.view(gdd_start="06-01"),
                                  D.view(gdd_marks=[{"at": 300, "name": "vines flower"}]),
                                  D.view(state=SourceState.STALE)])
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (720, 1280)])
def test_every_state_draws(view, size):
    draw(view, *size)


def test_only_what_changed_is_drawn_again():
    s = draw(D.view())
    before = dict(s.drawn)
    s.render(D.NOW + 1)
    assert s.drawn == before


@pytest.mark.parametrize("low", [4.0, -13.0, -31.0])
def test_the_hour_of_the_lowest_temperature_is_never_cut(monkeypatch, low):
    seen = words(monkeypatch)
    draw(D.view(night_low=low), hour_format="12h")
    when = build(D.view(night_low=low), hour_format="12h").night.low_when
    assert when and any(s.startswith("°C") and s.endswith(when) for s in seen), [s for s in seen if "°C" in s]
