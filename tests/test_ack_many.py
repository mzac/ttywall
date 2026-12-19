"""Store.ack_many: one pass, one save, one bump (issue #170)."""

from __future__ import annotations

from tests.conftest import FakeClock
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store


def mk(n: int = 5) -> Store:
    s = Store(clock=FakeClock())
    s.register_source("icinga", 30)
    s.publish("icinga", Snapshot(items=tuple(Item(f"svc/n{i}", f"n{i}", Severity.CRIT, "x") for i in range(n))))
    return s


def test_ack_many_single_bump_and_save():
    s = mk()
    saves = []
    s.save = lambda: saves.append(1)  # type: ignore[method-assign]
    s.path = "x"
    keys = [p.key for p in s.problems()]
    v = s.version
    found = s.ack_many(keys + ["nope"], by="keyboard at desk-1")
    assert found == keys
    assert s.version == v + 1 and len(saves) == 1
    assert all(p.acked for p in s.problems())
    assert s.ack_by(keys[0]) == "keyboard at desk-1"


def test_ack_many_matches_ack_and_skips_acked():
    s = mk(3)
    keys = [p.key for p in s.problems()]
    s.ack(keys[0])
    v = s.version
    assert s.ack_many([keys[0]], by="x") == [keys[0]]
    assert s.version == v  # nothing new: no bump
    assert s.ack_by(keys[0]) == ""
    assert s.ack_many([]) == []
