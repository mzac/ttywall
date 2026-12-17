"""A box's tag and border tell about what the box shows (widgets with ``shown_items``)."""

from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import Problem
from ttywall.render.layout import _shown_problems

T0 = 1_800_000_000.0


class Shows:
    def __init__(self, keys):
        self.keys = keys

    def shown_items(self, view):
        return self.keys


def test_box_tag_counts_only_the_items_the_widget_shows():
    probs = [Problem("k1", "ha", "entity/sensor.b", "B", Severity.WARN, "x", T0, False),
             Problem("k2", "ha", "entity/sensor.a", "A", Severity.CRIT, "x", T0, False),
             Problem("k3", "ha", "", "stale", Severity.UNKNOWN, "x", T0, False, synthetic=True)]
    got = _shown_problems(Shows({"entity/sensor.a"}), None, probs)
    assert [p.key for p in got] == ["k2", "k3"]  # the other entity's warning is not this box's; staleness is
    assert _shown_problems(Shows(set()), None, probs) == probs[2:]  # shows no items: only the source's own state
    assert _shown_problems(Shows(None), None, probs) == probs  # cannot say: the whole source

    class Broken:
        def shown_items(self, view):
            raise RuntimeError("bug")

    assert _shown_problems(Broken(), None, probs) == probs  # a widget bug never hides a problem


def test_rendered_box_tag_follows_shown_items():
    """End to end through render_page: the box showing only a fine entity is not tagged with another entity's
    warning, the box without shown_items still carries the whole source's state."""
    from tests.conftest import FakeClock
    from ttywall.core.state import Item, Snapshot, Store
    from ttywall.render.info import HeaderInfo
    from ttywall.render.layout import render_page
    from ttywall.render.term import LINUX_BLOCKS

    class Picks:
        def __init__(self, options):
            self.keys = set((options or {}).get("keys") or ())

        def shown_items(self, view):
            return {k for k in self.keys}

        def render(self, view, canvas, caps):
            canvas.text(0, 0, "x")

    class Whole:
        def __init__(self, options):
            pass

        def render(self, view, canvas, caps):
            canvas.text(0, 0, "y")

    clock = FakeClock(T0)
    s = Store(clock=clock)
    s.pages = {"p": {"grid": {"cols": 2, "rows": 1}, "boxes": [
        {"widget": "ha.picks", "at": [0, 0, 1, 1], "title": "FINE", "options": {"keys": ["entity/sensor.a"]}},
        {"widget": "ha.whole", "at": [1, 0, 1, 1], "title": "ALL"}]}}
    s.register_source("ha", 30, widgets={"picks": Picks, "whole": Whole})
    s.publish("ha", Snapshot(items=(Item("entity/sensor.a", "A", Severity.OK),
                                    Item("entity/sensor.b", "B", Severity.WARN, "too warm"))))
    s.tick()
    info = HeaderInfo(display_id="d", page_name="p", page_index=0, page_count=1, now=T0, timezone="UTC",
                      connected_since=T0)
    g = render_page(s, "p", 80, 10, LINUX_BLOCKS, 0, info)
    top = g.text_lines()[1]
    left, right = top[:40], top[40:]
    assert "FINE" in left and "warn" not in left
    assert "ALL" in right and "1 warn" in right
