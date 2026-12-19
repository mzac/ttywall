from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Item, Snapshot, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import ASCII_GLYPHS, LINUX_GLYPHS, UNICODE_GLYPHS


def canvas(w, h, glyphs=UNICODE_GLYPHS):
    g = Grid(w, h)
    return g, Canvas(g, glyphs=glyphs)


COLS = [
    W.Column("NAME", 6, 10),
    W.Column("STATUS", 6, 8),
    W.Column("NODE", 5, 4),
    W.Column("MESSAGE", 10, 1),
]
ROWS = [["sonarr", "CrashLoop", "node1", "back-off restarting container"], ["web", "ok", "node2", "-"]]


def test_table_drops_low_priority_columns_first():
    heads = {}
    for w in (80, 30, 20, 14, 6):
        g, c = canvas(w, 4)
        W.table(c, COLS, ROWS)
        heads[w] = g.row_text(0).split()
    assert heads[80] == ["NAME", "STATUS", "NODE", "MESSAGE"]
    assert heads[30] == ["NAME", "STATUS", "NODE"]
    assert heads[20] == ["NAME", "STATUS"] or heads[20] == ["NAME", "STATUS", "NODE"]
    assert heads[14] == ["NAME", "STATUS"]
    assert heads[6] == ["NAME"]


def test_table_truncates_and_overflow():
    g, c = canvas(20, 3)
    rows = [["r%d" % i, "x", "y", "z"] for i in range(10)]
    used = W.table(c, COLS, rows)
    assert used == 3
    assert "+" in g.row_text(2) and "more" in g.row_text(2)


def test_table_tiny_canvas_never_raises():
    for w in range(0, 6):
        for h in range(0, 4):
            g, c = canvas(w, h)
            W.table(c, COLS, ROWS)
            W.kv(c, [("a", "b")])
            W.bar(c, 0, 0, 10, 0.5, 2, 0)
            W.spark(c, 0, 0, 10, [1, 2, 3], 2)


def test_kv():
    g, c = canvas(30, 3)
    n = W.kv(c, [("cpu", "12%"), ("memory", W.Cell("91%", W.C_RED, True))])
    assert n == 2
    assert g.row_text(0).startswith("cpu     12%")
    assert g.get(8, 1)[1] == W.C_RED and g.get(8, 1)[3] == 1


def test_bar():
    g, c = canvas(10, 1)
    W.bar(c, 0, 0, 10, 0.5, W.C_GREEN, 0)
    full, empty = UNICODE_GLYPHS.shades[-1], UNICODE_GLYPHS.shades[1]
    assert g.row_text(0) == full * 5 + empty * 5
    W.bar(c, 0, 0, 10, 7.0, 2, 0)
    assert g.row_text(0) == full * 10
    W.bar(c, 0, 0, 10, float("nan"), 2, 0)
    assert g.row_text(0) == empty * 10


def test_spark_and_fallback():
    vals = [0, 1, 2, 3, 4, 5, 6, 7]
    for gl in (UNICODE_GLYPHS, LINUX_GLYPHS, ASCII_GLYPHS):
        g, c = canvas(8, 1, gl)
        W.spark(c, 0, 0, 8, vals, 6)
        t = g.row_text(0)
        assert t[0] == gl.spark[0] and t[-1] == gl.spark[-1]
        assert all(ch in gl.spark for ch in t)
    g, c = canvas(5, 1)
    W.spark(c, 0, 0, 5, [3, 3, 3], 6)  # flat
    assert g.row_text(0).strip() == UNICODE_GLYPHS.spark[0] * 3


def test_spark_buffer_ring():
    b = W.SparkBuffer(3)
    b.extend(range(10))
    assert b.values() == [7.0, 8.0, 9.0] and len(b) == 3


def test_border_styles():
    assert W.border_style(W.BoxState.CALM, 0) == W.BorderStyle("single", 8, 0, False)
    assert W.border_style(W.BoxState.WARN, 1).style == "single"
    a = W.border_style(W.BoxState.CRIT_FLASH, 0)
    b = W.border_style(W.BoxState.CRIT_FLASH, 1)
    # the border itself is steady; only the accent (corners, titles) alternates
    assert (a.style, a.fg, a.bold) == (b.style, b.fg, b.bold) == ("double", 9, True)
    assert a.accent == (17, 18, True) and b.accent == (19, 20, True)  # theme role slots (render.term V_*)
    assert W.border_style(W.BoxState.ACKED, 0).fg == 16
    assert W.border_style(W.BoxState.STALE, 0).style == "dotted"


def test_box_state(clock):
    s = Store(clock=clock)
    s.publish("a", Snapshot(items=(Item("w", "w", Severity.WARN),)))
    ps = [p for p in s.problems()]
    assert W.box_state(ps, s) is W.BoxState.WARN
    assert W.box_state([], s) is W.BoxState.CALM
    s.publish("a", Snapshot(items=(Item("c", "c", Severity.CRIT),), partial=True))
    assert W.box_state(s.problems(), s) is W.BoxState.CRIT_FLASH
    s.ack("a|c")
    assert W.box_state(s.problems(), s) is W.BoxState.WARN
    s.publish("a", Snapshot(removed=("w",), partial=True))
    assert W.box_state(s.problems(), s) is W.BoxState.ACKED
    s.publish("b", Snapshot(items=(Item("u", "u", Severity.UNKNOWN),)))
    assert W.box_state([p for p in s.problems() if p.source_id == "b"], s) is W.BoxState.STALE


def test_problems_order_and_acked(clock):
    s = Store(clock=clock)
    s.publish("a", Snapshot(items=(Item("1", "old-crit", Severity.CRIT),)))
    clock.advance(60)
    s.publish("b", Snapshot(items=(Item("2", "new-warn", Severity.WARN), Item("3", "acked-one", Severity.WARN))))
    s.ack("b|3")
    g, c = canvas(100, 8)
    W.draw_problems(c, s.problems(), s.clock(), resolved=[("c", "was-bad", clock.t - 300)])
    lines = g.text_lines()
    order = [next(i for i, ln in enumerate(lines) if k in ln) for k in ("old-crit", "new-warn", "acked-one", "was-bad")]
    assert order == sorted(order)
    assert "ack" in lines[order[2]] and "warn" in lines[order[2]]
    assert "CRIT" in lines[order[0]]


def test_problems_empty():
    g, c = canvas(20, 3)
    W.draw_problems(c, [], 0.0)
    assert "all clear" in g.row_text(0)


def test_state_label(clock):
    s = Store(clock=clock)
    s.register_source("a", 10)
    assert W.state_label([], s.view("a"))[0] == "NO DATA"
    s.publish("a", Snapshot(items=(Item("w", "w", Severity.WARN), Item("x", "x", Severity.WARN))))
    assert W.state_label(s.problems(), s.view("a"))[0] == "2 warn"
    clock.advance(200)
    s.tick()
    assert W.state_label(s.problems(), s.view("a"))[0].startswith("STALE 3")
    # an unreachable source (plugin raised) keeps its data on screen: the box says how old it is
    s.set_source_status("a", SourceState.FAILED, last_error="unreachable")
    assert W.state_label(s.problems(), s.view("a"))[0] == "FAILED 3 min"
    s.register_source("b", 10)
    s.set_source_status("b", SourceState.FAILED, last_error="unreachable")
    assert W.state_label([], s.view("b"))[0] == "FAILED"  # never had data
    assert W.fmt_age(59) == "59s" and W.fmt_age(7300) == "2h" and W.fmt_age(None) == "-"
