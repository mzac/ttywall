"""Boards of kind counter (#818): the numbers, what goes along, undo, reset, what is refused, and the text widget."""
from __future__ import annotations

import pytest

from tests.plugins.harness import check_golden
from tests.render.gfx import counter_data as D
from ttywall.core import boards as B
from ttywall.core import counter as C
from ttywall.plugins import board as P


def val(e, fid):
    d = e.get("shop/counter")
    return e.value(d, d.field_def(fid))


def nums(e, fid):
    return [r[0] for r in val(e, fid)]


def test_order_call_collect_without_a_number():
    e, _ = D.engine()
    assert [D.do(e, "order")["value"] for _ in range(3)] == ["1", "2", "3"]
    assert D.do(e, "call")["value"] == "1"          # the one waiting longest
    assert D.do(e, "call", 3)["value"] == "3"
    assert nums(e, "preparing") == ["2"] and nums(e, "ready") == ["1", "3"]
    assert D.do(e, "collect")["value"] == "1"       # ready longest
    assert nums(e, "ready") == ["3"]
    D.do(e, "collect", "3")
    assert D.do(e, "order")["value"] == "4"         # never the same number twice in a row
    assert D.do(e, "collect")["changed"] is False
    assert [D.do(e, "call")["value"] for _ in range(2)] == ["2", "4"]
    assert D.do(e, "call")["changed"] is False          # nobody is waiting


def test_numbers_of_a_till_and_the_next_one():
    e, _ = D.engine()
    assert D.do(e, "call", 9999)["value"] == "9999"  # not ordered here: it is ready all the same
    assert D.do(e, "order")["value"] == "1"         # and it starts again after the last one
    assert C.next_number("4", ["5", "6"]) == "7"


def test_numbers_only_never_names():
    e, _ = D.engine()
    for action, value, field in (("order", "Alex", None), ("call", "47a", None), ("call", 0, None),
                                 ("add", "Alex", "ready"), ("set", [["Sam"]], "preparing"), ("add", "10000", "ready"),
                                 ("collect", 12, None)):
        with pytest.raises(B.BoardError):
            D.do(e, action, value, field)
    with pytest.raises(B.BoardError):
        e.import_rows("shop/counter", "ready", "Alex\n", dry_run=False, by="t", origin="t")
    D.do(e, "order", 7)
    with pytest.raises(B.BoardError):
        D.do(e, "order", "007")                     # on the board already
    with pytest.raises(B.BoardError):
        D.do(e, "add", 7, "preparing")


def test_a_full_list():
    e, _ = D.engine()
    for _i in range(C.MAX_ORDERS):
        D.do(e, "order")
    with pytest.raises(B.BoardError):
        D.do(e, "order")
    for n in range(101, 101 + C.MAX_ORDERS + 1):
        e.command("shop/counter", "call", None, n, by=f"x{n}", origin="x")
    assert len(nums(e, "ready")) == C.MAX_ORDERS and nums(e, "ready")[0] == "102"


def test_a_generic_change_of_a_list_moves_and_remembers():
    e, t = D.engine()
    D.do(e, "order", 5)
    D.do(e, "add", 5, "ready")                      # as the list's text entity over MQTT does
    assert nums(e, "preparing") == [] and e.clock_state(e.get("shop/counter"))["called"] == "5"
    D.do(e, "undo")
    assert nums(e, "preparing") == ["5"] and nums(e, "ready") == []


def test_a_number_is_never_on_both_lists():
    e, _ = D.engine()
    D.do(e, "call", 5)
    D.do(e, "add", 5, "preparing")                  # a correction: it is not ready after all
    assert nums(e, "preparing") == ["5"] and nums(e, "ready") == []
    D.do(e, "undo")
    assert nums(e, "preparing") == [] and nums(e, "ready") == ["5"]


def test_the_state_does_not_grow_with_every_number():
    e, _ = D.engine()
    for n in range(1, 300):
        D.do(e, "call", n)
        D.do(e, "collect", n)
    st = e._state["shop/counter"]
    assert len(st["c"]["at"]) == 1 and len(st["u"]) == B.UNDO_STEPS


def test_specials_that_do_not_fit_are_counted():
    from ttywall.render import countermodel as M
    from ttywall.plugin_api import Canvas
    from ttywall.render.term import XTERM
    from ttywall.render.cells import Grid
    e, _ = D.engine()
    D.do(e, "set", [[f"Dish {i}", "", "9" * 100] for i in range(9)], "specials")
    g = Grid(40, 4)
    P.SpecialsWidget().draw(M.counter_of(e.rows()[0], D.NOW), Canvas(g, 0, 0, 40, 4, XTERM.glyphs))
    text = "\n".join(g.text_lines())
    assert "(3 of 9)" in text and "Dish 0" in text


def test_undo_and_reset_keep_the_specials():
    e, t = D.bakery()
    D.do(e, "collect", 47)
    D.do(e, "undo")
    assert nums(e, "ready") == ["44", "45", "47"]
    row = e.row(e.get("shop/counter"))
    assert row["counter"]["called"] == "47" and row["counter"]["since"] == D.NOW - 30   # undo announces nothing
    D.do(e, "reset")
    assert nums(e, "ready") == [] and nums(e, "preparing") == [] and len(val(e, "specials")) == 4
    assert val(e, "hours") and D.do(e, "order")["value"] == "1"
    D.do(e, "undo")
    D.do(e, "undo")
    assert nums(e, "ready") == ["44", "45", "47"]


def test_definition_and_hours():
    assert B.parse_defs("s", {"boards": [{"id": "c", "kind": "counter"}]})[0].counter
    assert B.check_options({"boards": [{"id": "c", "kind": "counter"}],
                            "fields": [{"board": "c", "id": "x"}]}) is not None
    assert C.closing_time("7:00 – 18:00") == "18:00" and C.closing_time("8 - 1 pm") == "1 pm"
    assert C.closing_time("by appointment") == "" and C.closing_time("") == ""


def test_widget_golden():
    e, _ = D.bakery()
    view = D.view_of(e)
    for name in ("numbers", "specials"):
        check_golden(f"board_{name}", P.BoardPlugin.widgets[name](), view)


def _engine(**entry):
    clock = [D.NOW]
    e = B.BoardEngine(lambda: clock[0])
    e.configure("shop", B.parse_defs("shop", {"boards": [{"id": "counter", "kind": "counter", **entry}]}))
    return e, clock


def test_ready_numbers_leave_by_themselves():
    e, t = _engine(ready_keep_minutes=5)
    D.do(e, "call", 1)
    t[0] += 200
    D.do(e, "call", 2)
    t[0] += 101
    e.tick("shop")
    assert nums(e, "ready") == ["2"]
    t[0] += 600
    e.tick("shop")
    assert nums(e, "ready") == []
    stays, t2 = _engine()
    D.do(stays, "call", 1)
    t2[0] += 10**6
    stays.tick("shop")
    assert nums(stays, "ready") == ["1"]


def test_bell_rings_when_a_number_becomes_ready():
    for bell, want in ((True, 2), (False, 0)):
        e, _ = _engine(bell=bell)
        rung: list = []
        e.add_listener(rung.append)
        D.do(e, "order")
        D.do(e, "call")
        D.do(e, "add", 9, "ready")
        D.do(e, "collect")
        D.do(e, "undo")
        assert len(rung) == want and all(ev.bell for ev in rung)


def test_prefix_and_bad_options():
    e, _ = _engine(number_prefix="A")
    D.do(e, "call", 47)
    assert e.row(e.get("shop/counter"))["counter"]["prefix"] == "A" and nums(e, "ready") == ["47"]
    for bad in ({"number_prefix": "ABC"}, {"number_prefix": "1"}, {"ready_keep_minutes": -1}):
        assert B.check_options({"boards": [{"id": "c", "kind": "counter", **bad}]}) is not None, bad
