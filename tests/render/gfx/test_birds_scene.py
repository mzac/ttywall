"""The "Birds heard today" page (#819)."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import birds_data as D  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.render import birdsmodel as M  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import birds as B  # noqa: E402


def scene(view, now=D.NOW, w=1920, h=1080, **options):
    s = gfx.make_scene("birds", w, h, source="birds", **options)
    s.set_data(view)
    return s, s.render(now)


def test_options_and_text_boxes():
    g = {"scene": "birds", "source": "garden"}
    assert pagescenes.normalise(g) == {"source": "garden", "title": "", "hour_format": "inherit", "alerts": True}
    assert [b["widget"] for b in pagescenes.text_boxes(g)] == ["garden.latest", "garden.today", "garden.chorus"]
    for bad in ({"scene": "birds"}, {**g, "hour_format": "25h"}, {**g, "title": "x" * 41}):
        with pytest.raises(ValueError):
            pagescenes.normalise(bad)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920), (3840, 2160), (320, 200)])
def test_sizes(size):
    assert scene(D.view(), w=size[0], h=size[1])[1].size == size


def test_states_are_drawn():
    failed = SourceView("birds", (), {}, SourceStatus(state=SourceState.FAILED, last_ok=None), D.NOW)
    pictures = [scene(v, now)[1].tobytes() for v, now in (
        (D.view(), D.NOW), (D.view(state=SourceState.FAILED), D.NOW), (D.view(empty=True), D.NOW),
        (D.view(sun=False), D.NOW), (failed, D.NOW), (None, D.NOW), (D.view(), D.NOW + 86400))]
    assert len(set(pictures)) == len(pictures)
    assert M.model(failed, D.NOW).reason == "the broker cannot be reached"


def test_only_what_changes_is_drawn_again():
    s, _ = scene(D.view())
    before = dict(s.drawn)
    s.render(D.NOW + 1)
    assert s.drawn == before


def test_the_chorus_and_the_span():
    m = M.model(D.view(), D.NOW)
    title, a, b, count = M.chorus(m)
    assert (title, a, b) == ("Dawn chorus", 4.5, 6.5) and count > 0
    assert M.span(m) == (3, 22)
    assert M.chorus(M.model(D.view(sun=False), D.NOW))[0] == "Busiest two hours"


def test_names_wrap_and_never_overflow():
    c = B.P.canvas(1920, 1080, 1.0)
    assert B.wrap_name(c, "Robin", (58, 40), 294) == (["Robin"], 58)
    for name in ("Northern Rough-winged Swallow", "Black-throated Blue Warbler of the Example Woodland", "X" * 60):
        lines, size = B.wrap_name(c, name, (58, 40), 294)
        assert all(c.tw(t, size, True) <= 295 for t in lines) and 1 <= len(lines) <= 2
