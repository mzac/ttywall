"""The picture of the ``sky.altitude`` box (#893), over the sky plugin's own night for a documentation place."""
from __future__ import annotations

import itertools
import json

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx import tonight_data as D  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import PixelEnv, validate_options  # noqa: E402
from ttywall.plugins.sky import SkyPlugin  # noqa: E402
from ttywall.render.gfx import tonight as G  # noqa: E402

ENV = PixelEnv(source="sky")
NIGHT = D.when(2, 10, 22, 47)


def widget(**options):
    return SkyPlugin.widgets["altitude"](options)


def state(w=None, now=NIGHT, view=None):
    return (w or widget()).pixel_state(view or D.view(now), ENV, now)


def picture(size, now=NIGHT, view=None, **options):
    w = widget(**options)
    view = view or D.view(now)
    assert w.pixel_state(view, ENV, now) is not None
    img = w.render_pixels(view, ENV, *size, now)
    assert img.size == size and img.mode == "RGB"
    return img


def drawn_labels(monkeypatch, size, now=NIGHT, **options):
    seen = []
    real = G.chart

    def spy(*args):
        seen.append(real(*args))
        return seen[-1]

    monkeypatch.setattr(G, "chart", spy)
    picture(size, now, **options)
    return seen[0]


def test_options():
    w = SkyPlugin.widgets["altitude"]
    schema = w.options_schema["properties"]["pixels"]
    assert schema["enum"] == ["auto", "off"] and schema["default"] == "auto"
    assert widget().pixels == "auto" and widget(pixels="off").pixels == widget(pixels=False).pixels == "off"
    assert state(widget(pixels="off")) is None
    validate_options(SkyPlugin, {"id": "s", "type": "sky"})


def test_the_curves_are_the_text_version_s_and_max_counts_them():
    own = [t["id"] for t in D.sky_facts(NIGHT)["targets"] if not t.get("suggested")]
    for most in (1, 4, 6):
        model, note = state(widget(max=most))
        assert [s.id for s in model.series] == ["Moon", *own[:most]] and note == ""
    assert len({s.colour for s in state(widget(max=6))[0].series[1:]}) == 6
    assert len(G.SERIES) >= 6


def test_twelve_hours():
    assert [t for _, t in state(widget(hour_format="12h"))[0].ticks][:2] == ["6 PM", "8 PM"]
    assert [t for _, t in state()[0].ticks][:2] == ["18", "20"]


def test_redraws_only_when_the_picture_changes():
    w = widget()
    at = D.when(2, 10, 22, 0)
    first = state(w, at)
    assert state(w, at + 60) == first and hash(first) == hash(state(w, at + 119))     # the countdown is not in it
    assert state(w, at + 120) != first
    day = D.when(2, 10, 12, 0)                                   # before the axis: no line for now, nothing moves
    assert state(w, day) == state(w, day + 3600)
    model = state(w, day)[0]
    assert not model.t0 <= model.now <= model.t1


@pytest.mark.parametrize("size", [(1260, 360), (1900, 300), (400, 500), (360, 160), (1, 1)])
def test_sizes(size):
    picture(size)
    picture(size, max=6, hour_format="12h")


def test_now_is_drawn():
    a, b = picture((1260, 360), D.when(2, 10, 21, 0)), picture((1260, 360), D.when(2, 11, 1, 0))
    assert ImageChops.difference(a, b).getbbox()


@pytest.mark.parametrize("size", [(1260, 360), (640, 300), (400, 500)])
@pytest.mark.parametrize("now", [NIGHT, D.when(2, 10, 17, 0), D.when(11, 5, 23, 0)])
def test_every_curve_is_named_and_no_label_over_another_or_the_edge(monkeypatch, size, now):
    labels = drawn_labels(monkeypatch, size, now)
    ids = [s.id for s in state(now=now)[0].series if any(a >= 0 for a in s.alt)]
    assert {name for name, _ in labels} == set(ids)
    for (a, x), (b, y) in itertools.combinations(labels, 2):
        assert not (x[0] < y[2] and x[2] > y[0] and x[1] < y[3] and x[3] > y[1]), (a, b)
    scale = max(0.75, min(2.0, size[0] / 940, size[1] / 250))
    for name, box in labels:
        assert box[0] >= 0 and box[2] <= size[0] / scale and box[1] >= 0 and box[3] <= size[1] / scale, name


@pytest.mark.parametrize("width", [480, 900])
def test_hour_labels_do_not_overlap(width):
    model = state(widget(hour_format="12h"))[0]
    c = G.P.canvas(width, 200, 1.0)
    out = G._tick_labels(c, model, 50, width - 10, width)
    spans = [(centre - c.tw(t, 17) / 2, centre + c.tw(t, 17) / 2) for _, centre, t in out]
    assert len(spans) >= 3 and spans[0][0] >= 0 and spans[-1][1] <= width
    assert all(a[1] < b[0] for a, b in zip(spans, spans[1:]))


@pytest.mark.parametrize("height", [90, 160, 250, 600])
def test_the_word_limit_is_never_over_an_altitude_label(height):
    def y_of(alt):
        return height * (1 - alt / 90)

    shown = 0
    for limit in range(0, 81):
        y = y_of(limit)
        scale = G._scale_labels(y, y_of)
        assert all(abs(v - y) >= 18 for v in scale.values())
        if G._limit_word_fits(y, scale.values()):
            shown += 1
            assert all(abs(v - y - 16) >= 16 for v in scale.values()), limit
    assert shown
    # the default, and a limit just above 30 degrees, where the word would lie over "30"
    assert height < 120 or G._limit_word_fits(y_of(30), G._scale_labels(y_of(30), y_of).values())
    assert height != 250 or not G._limit_word_fits(y_of(37), G._scale_labels(y_of(37), y_of).values())


def test_states():
    june = D.when(6, 21, 23, 0)
    assert state(now=june, view=D.view(june, lat=60.0))[1] == "No darkness tonight"
    assert state(now=june, view=D.view(june, lat=52.0))[1] == "No astronomical darkness: nautical only"
    assert state(view=D.view(NIGHT, state=SourceState.STALE))[1] == "old data"
    picture((960, 340), june, D.view(june, lat=75.0))
    # a failed source whose night is over: the reason instead of last night's curves
    later = D.when(2, 12, 22, 0)
    old = D.view(later, state=SourceState.FAILED, facts=D.sky_facts(NIGHT))
    model, _ = state(now=later, view=old)
    assert model.reason == "the sky data is from an earlier night" and not model.series
    picture((960, 340), later, old)
    # no position or no target: the text version says so
    assert state(view=D.view(facts={}, state=SourceState.FAILED, error="set the 'location' secret")) is None
    assert state(view=D.view(facts={**D.sky_facts(), "targets": []})) is None


def test_no_position_in_what_is_drawn():
    model = state(now=D.NOW)[0]
    text = json.dumps([model.tz, model.reason, [s.id for s in model.series]])
    assert "40.0" not in text and not hasattr(model, "lat")


@pytest.mark.parametrize("cols,rows,pictured", [(192, 54, True), (80, 30, True), (50, 54, False), (192, 20, False)])
def test_on_a_text_page_a_small_box_keeps_the_text(cols, rows, pictured):
    from tests.conftest import FakeClock
    from tests.render.test_layout import info
    from ttywall.config import build_config
    from ttywall.core.state import Snapshot, Store
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    store = Store(clock=FakeClock(NIGHT))
    facts = D.sky_facts(NIGHT)
    store.register_source("sky", 60.0, SkyPlugin.widgets)
    store.publish("sky", Snapshot(facts=facts))
    # 16 of 24 columns and 9 of 24 rows, the size the box was made for
    store.pages = build_config({"plugins": [{"id": "sky", "type": "sky"}],
                                "pages": {"p": {"grid": {"cols": 24, "rows": 24}, "boxes": [{"widget": "sky.altitude", "at": [0, 0, 16, 9]}]}}}).pages
    text = render_page(store, "p", cols, rows, LINUX_BLOCKS, 0, info(page_name="p"))
    assert not text.pixel_marks and any("M 45" in line for line in text.text_lines())
    grid = render_page(store, "p", cols, rows, LINUX_BLOCKS, 0, info(page_name="p"), pixels=PixelEnv())
    assert bool(grid.pixel_marks) is pictured
    if not pictured:
        assert grid.text_lines() == text.text_lines()
