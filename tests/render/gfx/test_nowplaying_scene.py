"""The Now playing page (#824)."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import nowplaying_data as D  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import nowplaying as N  # noqa: E402


def scene(view, now=D.NOW, w=1920, h=1080, **options):
    s = gfx.make_scene("nowplaying", w, h, source="np", **options)
    s.set_data(view)
    return s, s.render(now)


def test_options_and_text_boxes():
    g = {"scene": "nowplaying", "source": "np"}
    assert pagescenes.normalise(g) == {"source": "np", "title": "", "tz": "UTC", "hour_format": "inherit", "alerts": True}
    assert [b["widget"] for b in pagescenes.text_boxes(g)] == ["np.now", "np.queue", "np.history"]
    for bad in ({"scene": "nowplaying"}, {**g, "hour_format": "25h"}, {**g, "title": "x" * 41}):
        with pytest.raises(ValueError):
            pagescenes.normalise(bad)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920), (3840, 2160), (320, 200)])
def test_sizes(size):
    assert scene(D.view(), w=size[0], h=size[1])[1].size == size


def test_states_are_drawn():
    failed = SourceView("np", (), {}, SourceStatus(state=SourceState.FAILED, last_ok=None), D.NOW)
    views = (D.view(), D.view(state="paused"), D.view(state="stopped"), D.view(SourceState.FAILED),
             D.view(mode="homeassistant", duration=None), D.view(album="", year="", queue=[], history=[], spans=[]),
             failed, None)
    assert len({scene(v)[1].tobytes() for v in views}) == len(views)


def test_a_tick_redraws_only_what_moved():
    s, _ = scene(D.view())
    before = dict(s.drawn)
    s.render(D.NOW + 1)
    assert {k for k, v in s.drawn.items() if v != before[k]} == {"progress"}


def test_artists_never_share_a_colour_or_use_a_state_colour():
    got = N.colours(["a", "b", "c", "d", "e", "f", "a"])
    assert len(set(got.values())) == 6 and N.wx.AMBER not in got.values() and N.wx.RED not in got.values()
    assert N.colours([f"n{i}" for i in range(20)])


def test_long_titles_shrink_before_they_are_cut():
    c = N.P.canvas(1920, 1080, 1.0)
    assert N.title_lines(c, "Salt Road") == (150, ["Salt Road"])
    size, lines = N.title_lines(c, D.TITLE)
    assert 84 < size < 150 and len(lines) == 2 and "…" not in "".join(lines)
    size, lines = N.title_lines(c, "Every word of this very long title " * 5)
    assert size == 84 and len(lines) == 2 and lines[1].endswith("…")
    size, lines = N.title_lines(c, "X" * 200)
    assert size == 84 and all(c.tw(t, size, True) <= N.WIDE for t in lines)
