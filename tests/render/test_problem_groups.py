"""The problems list with grouping and two columns (issue #160): goldens at 240x67, 160x45 and 80x24."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import golden_dump
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
T0 = 1_800_000_000.0


def mk_store(clock, many: int = 0) -> Store:
    s = Store(clock=clock)
    s.pages = {
        "one": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
        "two": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12], "options": {"columns": 2}}]},
        "flat": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12], "options": {"group": "off"}}]},
    }
    for sid in ("icinga", "unifi"):
        s.register_source(sid, 30)
    items = [Item(f"service/node{i}!reboot", f"node{i} / Reboot Required", Severity.WARN, f"uptime {100 + i} days")
             for i in range(1, 7)]
    items += [Item(f"service/web{i}!tls", f"web{i} / Certificate", Severity.CRIT, f"expires in {i} days")
              for i in (1, 3, 4, 8, 9)]
    items += [Item("service/db1!disk", "db1 / Disk Full", Severity.CRIT, "98% used")]
    s.publish("icinga", Snapshot(items=tuple(items)))
    clock.advance(300)
    s.publish("unifi", Snapshot(items=(Item("ap/ap1", "ap1 offline", Severity.WARN, "no heartbeat"),
                                        Item("ap/ap2", "ap2 offline", Severity.WARN, "no heartbeat"))))
    s.ack("unifi|ap/ap2")
    if many:  # enough distinct problems to fill a list
        s.register_source("snmp", 30)
        s.publish("snmp", Snapshot(items=tuple(Item(f"link{i}/sw{i}", f"sw{i} port {i}", Severity.WARN, f"link flap {i}")
                                               for i in range(1, many + 1))))
    s.tick()
    return s


def info(now) -> HeaderInfo:
    return HeaderInfo(display_id="desk-1", page_name="p", page_index=0, page_count=1, now=now, timezone="UTC",
                      connected_since=T0)


def check(name, g):
    path = GOLDEN / f"{name}.txt"
    got = golden_dump(g)
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail(f"golden {name} did not exist; created, review and re-run")
        return
    assert got == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24)])
@pytest.mark.parametrize("page", ["one", "two"])
def test_golden_grouped(cols, rows, page):
    s = mk_store(FakeClock(T0), many=70 if page == "two" else 0)
    g = render_page(s, page, cols, rows, LINUX_BLOCKS, 0, info(s.clock()))
    check(f"problems_grouped_{page}_{cols}x{rows}", g)


def test_grouped_rows_and_flat_rows():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "one", 160, 45, LINUX_BLOCKS, 0, info(s.clock()))
    text = "\n".join(g.text_lines())
    assert "node1-6 / Reboot Required (6)" in text
    assert "web1, web3 +3 / Certificate (5)" in text
    assert "db1 / Disk Full" in text and "(1)" not in text
    assert "ap1 offline" in text and "ap2 offline" in text  # alike but one acked: not one group
    flat = "\n".join(render_page(s, "flat", 160, 45, LINUX_BLOCKS, 0, info(s.clock())).text_lines())
    assert flat.count("Reboot Required") == 6 and "(6)" not in flat


def test_two_columns_needs_width_and_fills_down_then_across():
    s = mk_store(FakeClock(T0))
    narrow = render_page(s, "two", 100, 12, LINUX_BLOCKS, 0, info(s.clock()))
    assert narrow.text_lines()[2].count("SEV") == 1  # 100 < 2 * 60 + 3: one list
    short = render_page(s, "two", 160, 45, LINUX_BLOCKS, 0, info(s.clock()))
    assert short.text_lines()[2].count("SEV") == 1  # everything fits in one list: keep the width
    # a flat list of 11 problems in 6 rows: 6 on the left, the rest on the right
    flat = Store(clock=FakeClock(T0))
    flat.publish("a", Snapshot(items=tuple(Item(f"i{i}", f"item{i:02d}", Severity.WARN, f"d{i}") for i in range(11))))
    g = Grid(160, 8)
    W.draw_problems(Canvas(g), flat.problems(), T0, group="off", columns=2)
    rows = g.text_lines()
    assert rows[0].count("SEV") == 2
    assert rows[1].find("item00") < 60 and rows[1].find("item06") > 60  # 7 rows a list (8 high, one header)
    assert sum(r.count("item") for r in rows) == 11


def test_counts_and_flashing_stay_per_problem():
    s = mk_store(FakeClock(T0))
    probs = s.problems()
    assert sum(1 for p in probs if p.title.endswith("Reboot Required")) == 6
    assert W.box_state(probs, s) is W.BoxState.CRIT_FLASH


def test_two_columns_selection_covers_one_list_only():
    from ttywall.render.cells import BoxMark
    from ttywall.render.overlays import REV_BG, draw_selection

    flat = Store(clock=FakeClock(T0))
    flat.publish("a", Snapshot(items=tuple(Item(f"i{i}", f"item{i:02d}", Severity.WARN, f"d{i}") for i in range(11))))
    g = Grid(160, 8)
    mark = BoxMark(index=0, widget="problems", title="PROBLEMS", source="", x=0, y=0, w=160, h=8)
    W.draw_problems(Canvas(g, marker=mark), flat.problems(), T0, group="off", columns=2)
    spans = {k: (x, w) for _y, x, w, k in mark.rows}
    left, right = spans["a|i0"], spans["a|i6"]
    assert left[0] == 0 and left[1] < 80 and right[0] > 80 and right[0] + right[1] <= 160
    assert draw_selection(g, mark, "a|i6")
    ry = next(y for y, _x, _w, k in mark.rows if k == "a|i6")
    row = [g.get(x, ry)[2] for x in range(160)]
    assert ry == next(y for y, _x, _w, k in mark.rows if k == "a|i0")
    assert row[right[0]] == REV_BG and row[10] != REV_BG  # item06 is beside item00: only the right list is reversed
