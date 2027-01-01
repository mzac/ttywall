"""The ``observatory.guiding`` and ``observatory.pointing`` boxes (#802): text and pixels. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import observatory_data as D  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.observatory import ObservatoryPlugin  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402
from tests.plugins.harness import render  # noqa: E402

ENV = PixelEnv(source="obs1", timezone="UTC")
BOXES = ("guiding", "pointing")


def widget(name, **options):
    return ObservatoryPlugin.widgets[name](options)


@pytest.mark.parametrize("name", BOXES)
@pytest.mark.parametrize("state", sorted(D.STATES))
def test_every_state_draws_at_several_sizes(name, state):
    view = D.STATES[state]()
    for cols, rows in ((40, 8), (80, 30)):
        render(widget(name), view, cols, rows, LINUX_BLOCKS)
    w = widget(name)
    if w.pixel_state(view, ENV, D.NOW) is not None:
        for size in ((960, 540), (500, 700), (300, 160), (1904, 1016)):
            assert w.render_pixels(view, ENV, *size, D.NOW).size == size


@pytest.mark.parametrize("name", BOXES)
def test_pixels_off_and_no_data_keep_the_text(name):
    assert widget(name, pixels="off").pixel_state(D.view(), ENV, D.NOW) is None
    assert widget(name).pixel_state(D.view(alpaca=None, phd2=None), ENV, D.NOW) is None
    assert widget(name).pixel_state(D.view(), ENV, D.NOW) is not None
    assert widget(name).pixel_state(D.view(status=SourceState.STALE), ENV, D.NOW) is not None      # says so


def test_tokens_change_with_the_picture_only():
    w = widget("guiding")
    first = w.pixel_state(D.view(), ENV, D.NOW)
    assert first == w.pixel_state(D.view(), ENV, D.NOW + 1)
    assert first != w.pixel_state(D.view(extra=D.guiding(seed=5)), ENV, D.NOW)
    start = D.NOW // 60 * 60
    p = widget("pointing")
    assert p.pixel_state(D.view(now=start), ENV, start) == p.pixel_state(D.view(now=start), ENV, start + 4)


def test_pointing_text_marks_the_spot_and_turns_east():
    view = D.view(extra={"target.name": "M 66"})
    left = render(widget("pointing"), view, 60, 27, LINUX_BLOCKS)
    right = render(widget("pointing", east="right"), view, 60, 27, LINUX_BLOCKS)
    assert "TRACKING" in left and "+ M 66" in left and "alt 41" in left
    mark = [line.index("+") for line in left.splitlines() if "+ M 66" in line][0]
    assert mark < 30 and right != left              # the target is in the east
    assert "below horizon" in render(widget("pointing"), D.view(extra={"mount.alt": -5.0}), 60, 27, LINUX_BLOCKS)


def test_a_guider_alone_is_no_missing_data(monkeypatch):
    from ttywall.render.gfx import observatory as G

    def fail(*a):
        raise AssertionError("drawn as missing data")

    monkeypatch.setattr(G, "_no_data", fail)
    w, view = widget("pointing"), D.view(alpaca=None)
    assert w.pixel_state(view, ENV, D.NOW) is not None
    assert w.render_pixels(view, ENV, 640, 400, D.NOW).size == (640, 400)
