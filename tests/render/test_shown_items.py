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
