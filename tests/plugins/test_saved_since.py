"""``read_since``/``write_since``: severity start times that sources keep across a restart (issue #297)."""

from __future__ import annotations

import json

from ttywall.plugin_api import Severity
from ttywall.plugins._common import read_since, write_since


class Ctx:
    def __init__(self) -> None:
        self.state = None
        self.saves = 0

    def load_state(self):
        return self.state

    def save_state(self, data) -> None:
        self.state, self.saves = data, self.saves + 1


def test_round_trip_and_save_only_on_change():
    ctx, saved = Ctx(), {}
    since = {"node/n1": (Severity.CRIT, 100.0), "entity/sensor.a": (Severity.WARN, 50.5)}
    write_since(ctx, since, saved)
    write_since(ctx, since, saved)
    assert ctx.saves == 1
    assert read_since(ctx) == since
    since.pop("node/n1")
    write_since(ctx, since, saved)
    assert ctx.saves == 2 and read_since(ctx) == {"entity/sensor.a": (Severity.WARN, 50.5)}


def test_damaged_values_are_ignored():
    ctx = Ctx()
    for bad in (None, [], {"since": 5}, {"since": {"a": "x", "b": [1, 2], "c": ["warn", "x"], "d": ["boom", 1],
                                                   "e": ["warn", True], "f": ["crit", 7]}}):
        ctx.state = bad
        out = read_since(ctx)
        assert out == ({"f": (Severity.CRIT, 7.0)} if isinstance(bad, dict) and isinstance(bad.get("since"), dict) else {})


def test_a_large_map_keeps_the_oldest_under_the_budget():
    ctx, saved = Ctx(), {}
    since = {f"pod/ns/{'p' * 200}-{i:05d}": (Severity.WARN, 1000.0 + i) for i in range(2000)}
    write_since(ctx, since, saved)
    back = read_since(ctx)
    assert 0 < len(back) < len(since)
    assert len(json.dumps(ctx.state)) < 64 * 1024
    assert min(t for _, t in back.values()) == 1000.0  # the oldest are the ones kept


def test_other_saved_fields_are_kept():
    """A caller that keeps more than the since times in the same state (kubernetes: restart history, #366)."""
    ctx, saved = Ctx(), {"restarts": {"pod/apps/a": [[10.0, 1], [20.0, 3]]}}
    write_since(ctx, {"node/n1": (Severity.WARN, 5.0)}, saved)
    assert ctx.state["restarts"] == {"pod/apps/a": [[10.0, 1], [20.0, 3]]}
    assert read_since(ctx) == {"node/n1": (Severity.WARN, 5.0)}
