"""The pictures of the ``satellites.passes`` and ``sky.planets`` boxes (#897)."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")
pytest.importorskip("sgp4")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx import satellites_data as S  # noqa: E402
from tests.render.gfx import tonight_data as T  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.satellites import SatellitesPlugin  # noqa: E402
from ttywall.plugins.sky import SkyPlugin  # noqa: E402

ENV = PixelEnv(timezone="UTC")
NIGHT = T.when(2, 10, 22, 0)
SIZES = [(620, 400), (620, 200), (1240, 400), (300, 120), (240, 96), (288, 128), (1, 1)]


def passes(**options):
    return SatellitesPlugin.widgets["passes"](options)


def planets(**options):
    return SkyPlugin.widgets["planets"](options)


def picture(w, view, now, size):
    assert w.pixel_state(view, ENV, now) is not None
    img = w.render_pixels(view, ENV, *size, now)
    assert img.size == size and img.mode == "RGB"
    return img


@pytest.mark.parametrize("make", [passes, planets])
def test_options(make):
    schema = type(make()).options_schema["properties"]["pixels"]
    assert schema["enum"] == ["auto", "off"] and schema["default"] == "auto"
    assert make().pixels == "auto" and make(pixels="off").pixels == make(pixels=False).pixels == "off"
    assert make(pixels="off").pixel_state(T.view(NIGHT), ENV, NIGHT) is None


@pytest.mark.parametrize("size", SIZES)
def test_sizes(size):
    for view in (S.view(), S.view(quiet=True), S.view(location=False), S.view(state=SourceState.FAILED)):
        picture(passes(), view, S.NOW, size)
    picture(planets(), T.view(NIGHT), NIGHT, size)
    picture(planets(hour_format="12h"), T.view(NIGHT), NIGHT, size)


def test_passes_max_and_visible_only():
    view = S.view()
    every = passes().pixel_state(view, ENV, S.NOW).passes
    assert len(every) > 3 and passes(max=3).pixel_state(view, ENV, S.NOW).passes == every[:3]
    seen = passes(visible_only=True).pixel_state(view, ENV, S.NOW).passes
    assert all(p.visible for p in seen) and len(seen) == sum(p.visible for p in every)
    assert every[0].live and every[0].mins > 0 and 0 <= every[0].done <= 100


def test_passes_are_drawn_once_a_minute():
    view = S.view()
    w = passes()
    minute = S.NOW // 60 * 60 + 60
    later = [p for p in view.facts["passes"] if p["rise"] > minute + 60]
    view.facts["passes"] = later                   # none begins or ends within the minute
    states = {w.pixel_state(view, ENV, minute + s) for s in range(0, 60, 5)}
    assert len(states) == 1 and w.pixel_state(view, ENV, minute + 60) not in states


def test_passes_times_follow_the_source():
    view = S.view()
    view.facts["time_format"] = "12h"
    assert passes().pixel_state(view, ENV, S.NOW).passes[0].rise.endswith("M")


def test_passes_states():
    assert passes().pixel_state(S.view(location=False), ENV, S.NOW).no_location
    assert passes().pixel_state(S.view(state=SourceState.FAILED), ENV, S.NOW).state
    assert passes().pixel_state(S.view(quiet=True), ENV, S.NOW).stale == 9.4
    view = S.view()
    view.facts["passes"] = []
    assert passes().pixel_state(view, ENV, S.NOW).passes == ()
    picture(passes(), view, S.NOW, (620, 400))


def test_planets_model():
    model, rows, moons, note = planets().pixel_state(T.view(NIGHT), ENV, NIGHT)
    facts = {p["name"]: p for p in T.sky_facts(NIGHT)["planets"]}
    assert {r.name for r in rows} == set(facts) and note == ""
    assert [r.observable for r in rows] == sorted((r.observable for r in rows), reverse=True)
    for r in rows:
        assert r.observable == (facts[r.name]["hours"] > 0)
        for a, b in r.high:
            assert model.t0 <= a < b <= model.t1 and any(x <= a and b <= y for x, y in r.up)
    assert [m[0] for m in moons] == ["Io", "Europa", "Ganymede", "Callisto"]
    assert planets(hour_format="12h").pixel_state(T.view(NIGHT), ENV, NIGHT)[1][0].rise_text.endswith("M")


def test_planets_line_for_now_only_during_the_night():
    w, day = planets(), T.when(2, 10, 12, 0)
    model = w.pixel_state(T.view(day), ENV, day)[0]
    assert not model.t0 <= model.now <= model.t1
    night = w.pixel_state(T.view(NIGHT), ENV, NIGHT)[0]
    assert night.t0 <= night.now <= night.t1
    a, b = picture(planets(), T.view(NIGHT), NIGHT, (620, 400)), picture(planets(), T.view(NIGHT), NIGHT + 7200, (620, 400))
    assert ImageChops.difference(a, b).getbbox()


def test_planets_states():
    assert planets().pixel_state(T.view(facts={}, state=SourceState.FAILED), ENV, NIGHT) is None
    assert planets().pixel_state(T.view(facts={**T.sky_facts(NIGHT), "planets": []}), ENV, NIGHT) is None
    assert planets().pixel_state(T.view(NIGHT, state=SourceState.STALE), ENV, NIGHT)[3] == "old data"
    later = T.when(2, 12, 22, 0)
    old = T.view(later, state=SourceState.FAILED, facts=T.sky_facts(NIGHT))
    model, rows, _moons, _note = planets().pixel_state(old, ENV, later)
    assert model.reason and not rows
    picture(planets(), old, later, (620, 400))
    june = T.when(6, 21, 23, 0)
    picture(planets(), T.view(june, lat=75.0), june, (620, 400))


@pytest.mark.parametrize("widget,plugin", [("satellites.passes", "satellites"), ("sky.planets", "sky")])
def test_on_a_text_page(widget, plugin):
    from tests.conftest import FakeClock
    from tests.render.test_layout import info
    from ttywall.config import build_config
    from ttywall.core.state import Snapshot, Store
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    now = NIGHT if plugin == "sky" else S.NOW
    facts = (T.view(now) if plugin == "sky" else S.view()).facts
    store = Store(clock=FakeClock(now))
    store.register_source(plugin, 60.0, (SkyPlugin if plugin == "sky" else SatellitesPlugin).widgets)
    store.publish(plugin, Snapshot(facts=facts))
    store.pages = build_config({"plugins": [{"id": plugin, "type": plugin}], "pages": {"p": {
        "grid": {"cols": 24, "rows": 24}, "boxes": [{"widget": widget, "at": [0, 0, 8, 9]}]}}}).pages
    text = render_page(store, "p", 192, 54, LINUX_BLOCKS, 0, info(page_name="p"))
    assert not text.pixel_marks
    assert render_page(store, "p", 192, 54, LINUX_BLOCKS, 0, info(page_name="p"), pixels=PixelEnv()).pixel_marks
    assert not render_page(store, "p", 80, 24, LINUX_BLOCKS, 0, info(page_name="p"), pixels=PixelEnv()).pixel_marks


def drawn_text(monkeypatch, make):
    """(text, baseline, size) of everything written into a picture, in reference units."""
    from ttywall.render.gfx import wxcanvas as wx

    out, real = [], wx.C.text

    def text(self, x, y, t, size, *a, **k):
        out.append((t, y, size))
        return real(self, x, y, t, size, *a, **k)

    monkeypatch.setattr(wx.C, "text", text)
    make()
    return out


@pytest.mark.parametrize("size", [(800, 250), (620, 400), (620, 130)])
def test_pass_names_stay_inside_their_card(monkeypatch, size):
    texts = drawn_text(monkeypatch, lambda: picture(passes(), S.view(), S.NOW, size))
    name, base, px = next(t for t in texts if t[0].startswith("ISS"))
    assert base - px * 0.75 >= 8, (name, base, px)


def test_narrow_boxes_keep_what_matters(monkeypatch):
    view = S.view()
    view.facts["time_format"] = "12h"
    texts = [t[0] for t in drawn_text(monkeypatch, lambda: picture(passes(), view, S.NOW, (240, 96)))]
    assert any(t.startswith("ISS") for t in texts) and any("59°" in t for t in texts) and "SE" not in texts
    w = planets(hour_format="12h")
    texts = [t[0] for t in drawn_text(monkeypatch, lambda: picture(w, T.view(NIGHT), NIGHT, (288, 128)))]
    assert "Jupiter" in texts and not any(" - " in t for t in texts)        # no rise and set: the chart has the room


def test_the_text_version_of_the_tonight_page_has_no_pictures():
    from ttywall.core import pagescenes

    for extra in ({}, {"conditions": "wx"}):
        boxes = pagescenes.text_boxes({"scene": "tonight", "source": "sky", **extra})
        assert [b["options"].get("pixels") for b in boxes if b["widget"] == "sky.altitude"] == ["off"]


@pytest.mark.parametrize("clock", ["24h", "12h"])
def test_pass_cards_never_cut_the_direction(monkeypatch, clock):
    """#918: a narrow card said "from…"; the text is shortened in steps and keeps where the pass rises."""
    from ttywall.render.gfx import satellites as G

    view = S.view()
    view.facts["time_format"] = clock
    drawn, cards, real = [], [], G._pass_card

    def card(c, x, y, w, h, p, *a):
        del drawn[:]
        real(c, x, y, w, h, p, *a)
        cards.append((p, [t[0] for t in drawn]))

    monkeypatch.setattr(G, "_pass_card", card)
    drawn = drawn_text(monkeypatch, lambda: None)
    for height in (96, 250, 300, 400):
        for width in range(230, 1301, 6):
            del cards[:]
            picture(passes(), view, S.NOW, (width, height))
            assert cards
            for p, texts in cards:
                assert G.compass(p.rise_az) in " ".join(texts).split(), (width, height, texts)
                assert not [t for t in texts if t.endswith("…") and not p.name.startswith(t[:-1])], (width, height, texts)
