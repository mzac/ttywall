"""The picture of the ``due_dates.list`` box (#993), over synthetic dates."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import duedates_data as D  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.plugins.due_dates import ListWidget  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

ENV = PixelEnv(source="due")


def picture(size, view=None):
    w, view = ListWidget(), view or D.view()
    if w.pixel_state(view, ENV, D.NOW) is None:
        return None
    img = w.render_pixels(view, ENV, *size, D.NOW)
    assert img.size == size and img.mode == "RGB"
    return img


def has(img, colour):
    return sum(n for n, c in img.getcolors(1 << 20) if max(abs(a - b) for a, b in zip(c, colour)) <= 8) >= 8


@pytest.mark.parametrize("size", [(960, 420), (320, 128), (1900, 220), (400, 900), (1, 1)])
def test_sizes(size):
    picture(size)
    picture(size, D.view(state=SourceState.FAILED))


def test_options_and_token():
    assert ListWidget({"pixels": False}).pixel_state(D.view(), ENV, D.NOW) is None
    assert picture((640, 360), D.view({})) is None              # no dates: the text says so
    w = ListWidget()
    first = w.pixel_state(D.view(), ENV, D.NOW)
    assert hash(first) and w.pixel_state(D.view(), ENV, D.NOW + 60) == first
    assert w.pixel_state(D.view(), ENV, D.NOW + 86400) != first    # a day less, without a new publish


def test_colours_follow_the_levels():
    assert has(picture((960, 420)), wx.CRIT) and has(picture((960, 420)), wx.AMBER)
    calm = picture((960, 420), D.view({"items": [{"name": "Far", "date": "2028-01-01"}]}))
    assert not has(calm, wx.CRIT) and not has(calm, wx.AMBER)
