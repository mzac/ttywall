"""The core ``strip`` widget (#159): one coloured cell per source, two lines when narrow."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info
from ttywall.core.pageoptions import check_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import stripwidget as S
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS, XTERM_ASCII


def mk_store() -> Store:
    s = Store(clock=FakeClock(T0))
    for sid in ("k8s", "net", "icinga", "ups", "dns"):
        s.register_source(sid, 30, widgets={})
    s.publish("k8s", Snapshot(items=(Item("n1", "node1", Severity.OK, "ready"),), facts={"strip": "8/8"}))
    s.publish("net", Snapshot(items=(Item("wan", "WAN", Severity.OK, "up"),), facts={"strip": "ok 14 ms"}))
    s.publish("icinga", Snapshot(items=tuple(
        [Item(f"w{i}", f"warn {i}", Severity.WARN, "w") for i in range(8)]
        + [Item(f"c{i}", f"crit {i}", Severity.CRIT, "c") for i in range(4)])))
    s.publish("ups", Snapshot(items=(Item("bat", "Battery", Severity.OK, "100 %"),), facts={"strip": "100% 1h"}))
    s.publish("dns", Snapshot(items=(Item("a", "a.example.com", Severity.CRIT, "down"),)))
    s.tick()
    return s


def draw(store, options, w, h, profile=LINUX_BLOCKS):
    g = Grid(w, h)
    S.draw_strip(Canvas(g, glyphs=profile.glyphs), store, options)
    return g, g.text_lines()


def test_one_line_cells_and_colours():
    s = mk_store()
    g, lines = draw(s, {"sources": ["k8s", "net", {"source": "ups", "label": "UPS"}]}, 80, 1)
    assert "K8S 8/8" in lines[0]
    assert "NET ok 14 ms" in lines[0] and "UPS 100% 1h" in lines[0] and " \u00b7 " in lines[0]
    x = lines[0].index("ok 14")
    assert g.fg[x] == W.C_LIGHTGREEN


def test_strip_text_is_sanitised_and_cut():
    s = mk_store()
    s.publish("k8s", Snapshot(items=(), facts={"strip": "a\x1b[2Jb" + "x" * 80}))
    text, _, _ = S.cell(s, "k8s")
    assert "\x1b" not in text and len(text) <= S.MAX_STRIP


def test_default_text_counts_and_ack():
    s = mk_store()
    text, fg, dim = S.cell(s, "icinga")
    assert text == "4c 8w" and fg == W.C_RED and not dim
    key = next(p.key for p in s.problems() if p.source_id == "icinga" and p.severity is Severity.CRIT)
    s.ack(key)
    text, fg, _ = S.cell(s, "icinga")
    assert text == "3c 8w 1c(ack)" and fg == W.C_RED
    assert S.cell(s, "dns")[0] == "1c"
    assert S.cell(s, "nope") == ("missing", W.C_DIM, True)


def test_acknowledged_only_keeps_its_severity_colour():
    s = mk_store()
    s.publish("net", Snapshot(items=(Item("wan", "WAN", Severity.WARN, "slow"),)))
    s.tick()
    s.ack(next(p.key for p in s.problems() if p.source_id == "net"))
    assert S.cell(s, "net") == ("1w(ack)", W.C_AMBER, True)
    for p in [p for p in s.problems() if p.source_id == "icinga"]:
        s.ack(p.key)
    assert S.cell(s, "icinga") == ("4c(ack) 8w(ack)", W.C_RED, True)


def test_stale_source_is_dim_amber():
    s = mk_store()
    s.clock.advance(600)
    s.tick()
    text, fg, dim = S.cell(s, "net")
    assert text in ("stale", "failed") and dim and fg in (W.C_AMBER, W.C_RED)


def test_wraps_to_two_lines_then_plus_n():
    s = mk_store()
    _, lines = draw(s, {}, 30, 2)
    assert lines[1].strip() and "+" in "".join(lines)
    _, one = draw(s, {}, 30, 1)
    assert one[0].rstrip().endswith(tuple("0123456789")) and "+" in one[0]
    _, two = draw(s, {}, 60, 3)
    assert not two[2].strip()


def test_compact_and_ascii():
    s = mk_store()
    _, c = draw(s, {"compact": True}, 100, 1)
    assert "\u00b7" not in c[0]
    _, a = draw(s, {}, 100, 1, XTERM_ASCII)
    assert "\u00b7" not in a[0] and "|" in a[0]


def _page(**opts):
    return {"p1": {"boxes": [{"widget": "strip", "at": [0, 0, 12, 1], "options": opts}]}}


def test_options_are_checked():
    assert check_pages(_page(sources=["a", {"source": "b", "label": "B"}], compact=True), {}) == []
    assert check_pages(_page(), {}) == []
    assert "compact" in check_pages(_page(compact="yes"), {})[0]
    assert "unknown option" in check_pages(_page(colour="red"), {})[0]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8)])
def test_golden(cols, rows):
    s = mk_store()
    n = rows - 2  # one grid row per text row between header and footer
    boxes = [{"widget": "strip", "at": [0, 0, 12, 2], "options": {}},
             {"widget": "problems", "at": [0, 2, 12, n - 2]}]
    s.pages = {"st": {"title": "Strip", "grid": {"cols": 12, "rows": n}, "boxes": boxes}}
    g = render_page(s, "st", cols, rows, LINUX_BLOCKS, 0, info(page_name="st", page_count=1, now=s.clock()))
    check_golden(f"strip_{cols}x{rows}", g)


def test_holding_page_counts_strip_boxes():
    from types import SimpleNamespace
    from ttywall.core.dashboards import holding_pages

    s = mk_store()
    cfg = SimpleNamespace(pages={
        "a": {"boxes": [{"widget": "strip", "options": {"sources": ["net"]}}]},
        "b": {"boxes": [{"widget": "strip", "options": {"sources": ["dns"]}}]},
        "c": {"boxes": [{"widget": "strip"}]}})
    assert holding_pages(s, cfg, ["a", "b", "c"]) == ["b", "c"]


def test_hide_ok_keeps_problem_and_failed_sources():
    s = mk_store()
    _, lines = draw(s, {"sources": ["k8s", "net", "icinga", "dns", "gone"], "hide_ok": True}, 80, 1)
    assert "K8S" not in lines[0] and "NET" not in lines[0]
    assert "ICINGA" in lines[0] and "DNS" in lines[0] and "GONE" in lines[0]


def test_hide_ok_all_ok():
    s = mk_store()
    _, lines = draw(s, {"sources": ["k8s", "net"], "hide_ok": True}, 40, 1)
    assert lines[0].strip() == "all ok"
