"""The pictures of the ``skycast`` boxes (#896)."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx import skycast_data as D  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.skycast import SkycastPlugin  # noqa: E402

ENV = PixelEnv(source="cast")
SIZES = {"now": (620, 140), "hours": (1260, 180), "outlook": (620, 140)}


def widget(name, **options):
    return SkycastPlugin.widgets[name](options)


def state(name, view=None, **options):
    view = view or D.view()
    return widget(name, **options).pixel_state(view, ENV, view.now)


@pytest.mark.parametrize("name", list(SIZES))
def test_options(name):
    schema = SkycastPlugin.widgets[name].options_schema["properties"]["pixels"]
    assert schema["enum"] == ["auto", "off"] and schema["default"] == "auto"
    assert state(name, pixels="off") is None and state(name, pixels=False) is None
    empty = SourceView("cast", (), {}, SourceStatus(SourceState.FAILED, None, "x", 3600), D.NOW)
    assert state(name, empty) is None and state(name) is not None


@pytest.mark.parametrize("name", list(SIZES))
@pytest.mark.parametrize("factor", [0.5, 1, 2])
def test_sizes_and_shapes(name, factor):
    w, h = (int(v * factor) for v in SIZES[name])
    for size in ((w, h), (420, 420), (1, 1)):
        for options in ({}, {"hour_format": "12h"}):
            box = widget(name, **options)
            view = D.view(seeing=factor != 2)
            assert box.pixel_state(view, ENV, view.now) is not None
            img = box.render_pixels(view, ENV, *size, view.now)
            assert img.size == size and img.mode == "RGB"


def test_hours_model():
    m = state("hours")
    assert len(m.labels) == 24 and m.labels[0] == "16"
    rows = {key: cells for key, _, cells in m.rows}
    assert list(rows) == ["cloud", "seeing", "transparency", "jet", "wind", "dew"]
    assert rows["cloud"][0].warn and not rows["cloud"][1].warn          # 35 % over 30, 30 % not
    assert rows["wind"][15].warn and not rows["wind"][0].warn
    assert rows["dew"][12].warn
    assert rows["cloud"][3].q > rows["cloud"][0].q                      # brighter = better
    assert [k for k, _, _ in state("hours", D.view(seeing=False)).rows] == ["cloud", "jet", "wind", "dew"]
    assert state("hours", hour_format="12h").labels[0] == "4 PM"


def test_missing_is_unknown_not_zero():
    cells = state("hours", D.view(hours=5)).rows[0][2]
    assert cells[4].text != "?" and cells[5].text == "?" and cells[5].q is None and not cells[5].warn
    night = state("outlook", D.view(hours=5)).nights[0]
    assert {s for _, s, _ in night.hours} == {"good", "unknown"}


def test_outlook_model():
    m = state("outlook")
    assert [n.name for n in m.nights] == ["Tonight", "Thursday", "Friday"]
    assert m.ticks == ("18", "00", "06") and m.now is None
    assert [at for at, _, _ in m.nights[0].hours] == list(range(12))
    assert m.nights[0].good == sum(s == "good" for _, s, _ in m.nights[0].hours) > 0
    assert m.nights[0].phrase[0].startswith("clear until")
    later = state("outlook", D.view(D.when(11, 1, 0)))
    assert later.nights[0].name == "Tonight" and later.now == 7.0
    assert later.nights[0].good < m.nights[0].good
    assert state("outlook", hour_format="12h").ticks == ("6 PM", "12 AM", "6 AM")


@pytest.mark.parametrize("name", list(SIZES))
def test_credit_age_and_old(name):
    m = state(name)
    assert m.stamp.credit == "Open-Meteo CC BY 4.0, 7Timer!" and m.stamp.age == "forecast 22 min old"
    assert not m.stamp.old
    assert state(name, D.view(age=14 * 3600)).stamp.old and state(name, D.view(state=SourceState.STALE)).stamp.old
    w = widget(name)
    fresh = w.render_pixels(D.view(), ENV, *SIZES[name], D.NOW)
    old = widget(name).render_pixels(D.view(state=SourceState.STALE), ENV, *SIZES[name], D.NOW)
    assert ImageChops.difference(fresh, old).getbbox()


@pytest.mark.parametrize("name", list(SIZES))
def test_token_changes_only_with_the_picture(name):
    w, view = widget(name), D.view()
    first = w.pixel_state(view, ENV, D.NOW)
    again = replace(view, now=D.NOW + 5)
    assert w.pixel_state(again, ENV, D.NOW + 5) == first and hash(first)


@pytest.mark.parametrize("name,cols,rows,pictured", [("hours", 159, 13, True), ("outlook", 79, 10, True),
                                                     ("now", 79, 10, True), ("hours", 48, 13, False),
                                                     ("outlook", 50, 10, False), ("now", 40, 8, False)])
def test_on_a_text_page_a_small_box_keeps_the_text(name, cols, rows, pictured):
    from tests.conftest import FakeClock
    from tests.render.test_layout import info
    from ttywall.config import build_config
    from ttywall.core.state import Snapshot, Store
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    store = Store(clock=FakeClock(D.NOW))
    store.register_source("cast", 60.0, SkycastPlugin.widgets)
    store.publish("cast", Snapshot(facts=dict(D.view().facts)))
    store.pages = build_config({
        "plugins": [{"id": "cast", "type": "skycast", "location": "40.0,-75.0"}],
        "pages": {"p": {"grid": {"cols": 1, "rows": 1}, "boxes": [{"widget": f"cast.{name}", "at": [0, 0, 1, 1]}]}},
    }).pages
    text = render_page(store, "p", cols, rows, LINUX_BLOCKS, 0, info(page_name="p"))
    assert not text.pixel_marks
    grid = render_page(store, "p", cols, rows, LINUX_BLOCKS, 0, info(page_name="p"), pixels=PixelEnv())
    assert bool(grid.pixel_marks) is pictured
    if not pictured:
        assert grid.text_lines() == text.text_lines()


def _drawn(monkeypatch, name, view, w, h):
    from ttywall.render.gfx import wxcanvas

    texts, plain = [], wxcanvas.C.text

    def text(self, x, y, s, *args, **kw):
        texts.append(s)
        return plain(self, x, y, s, *args, **kw)

    monkeypatch.setattr(wxcanvas.C, "text", text)
    box = widget(name)
    box.pixel_state(view, ENV, view.now)
    box.render_pixels(view, ENV, w, h, view.now)
    return texts


@pytest.mark.parametrize("size", [(1900, 500), (400, 300)])
def test_a_wide_value_in_a_narrow_column_is_smaller_not_missing(monkeypatch, size):
    assert ">2.5" in _drawn(monkeypatch, "hours", D.view(), *size)


def test_a_double_size_box_still_shows_24_hours(monkeypatch):
    assert "15" in _drawn(monkeypatch, "hours", D.view(), 1900, 500)


def test_a_short_phrase_names_the_clear_hours(monkeypatch):
    texts = _drawn(monkeypatch, "outlook", D.view(), 420, 80)
    assert "clear until 04" in texts and "clear from 23" in texts


def test_a_night_without_forecast_is_not_called_bad(monkeypatch):
    texts = _drawn(monkeypatch, "outlook", D.view(hours=0), 620, 140)
    assert "none good" not in texts and "no forecast" in texts
