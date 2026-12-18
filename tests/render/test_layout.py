from __future__ import annotations

import os
from pathlib import Path

import pytest

from ttywall.core.severity import Severity
from ttywall.core.state import FlashPolicy, Item, ProblemsPolicy, Snapshot, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas
from ttywall.render.diff import diff
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import Page, parse_page, box_rects, render_page
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII
from tests.conftest import FakeClock
from tests.render.termmodel import normalize, replay

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
T0 = 1_800_000_000.0  # fixed epoch for goldens


class NodesWidget:
    def __init__(self, options):
        self.options = options

    def render(self, view, canvas, caps):
        cols = [W.Column("NODE", 5, 10), W.Column("CPU", 4, 8, "r"), W.Column("MEM", 4, 7, "r"), W.Column("PODS", 4, 4, "r"), W.Column("AGE", 4, 2, "r")]
        rows = [[i.key, i.labels.get("cpu", "-"), i.labels.get("mem", "-"), "38", "34d"] for i in view.items]
        W.table(canvas, cols, rows)


class SummaryWidget:
    def __init__(self, options):
        self.options = options

    def render(self, view, canvas, caps):
        n = W.kv(canvas, [("nodes", f"{len(view.items)}"), ("api latency", "41 ms"), ("etcd", W.Cell("leader node3", W.C_GREEN))])
        W.bar(canvas, 0, n, max(0, canvas.w - 6), 0.62, W.C_GREEN)
        W.spark(canvas, 0, n + 1, 24, [1, 3, 2, 5, 8, 6, 4, 3, 2, 2, 3, 5, 7, 6, 4, 2], W.C_CYAN)


class BoomWidget:
    def __init__(self, options):
        pass

    def render(self, view, canvas, caps):
        canvas.text(0, 0, "partial draw")
        raise RuntimeError("kaboom")


PAGES = {
    "overview": {
        "title": "Overview",
        "grid": {"cols": 12, "rows": 12},
        "boxes": [
            {"widget": "problems", "at": [0, 0, 6, 5]},
            {"widget": "k8s.nodes", "at": [6, 0, 6, 6], "title": "KUBERNETES"},
            {"widget": "k8s.summary", "at": [0, 5, 6, 4]},
            {"widget": "net.links", "at": [0, 9, 3, 3], "title": "NETWORK"},
            {"widget": "old.nodes", "at": [6, 6, 3, 6]},
            {"widget": "bad.boom", "at": [9, 6, 3, 6]},
            {"widget": "nosuch.thing", "at": [3, 9, 3, 3]},
        ],
    },
    "second": {"grid": {"cols": 2, "rows": 1}, "boxes": [{"widget": "k8s.nodes", "at": [0, 0, 2, 1]}]},
}


def mk_store(clock, *, crit=True, policy=None) -> Store:
    s = Store(clock=clock, policy=policy)
    s.pages = PAGES
    w = {"nodes": NodesWidget, "summary": SummaryWidget, "links": NodesWidget, "boom": BoomWidget}
    for sid in ("k8s", "net", "old", "bad"):
        s.register_source(sid, 30, widgets=w)
    nodes = tuple(
        Item(f"node{i}", f"node{i}", Severity.OK, labels={"cpu": f"{10 + i * 7}%", "mem": f"{40 + i * 5}%"})
        for i in range(1, 6)
    )
    s.publish("old", Snapshot(items=nodes[:2]))
    clock.advance(200)
    s.publish("k8s", Snapshot(items=nodes + (Item("pvc-3f2a", "pvc-3f2a (grafana-data)", Severity.WARN, "degraded: 2/3 replicas"),)))
    items = (Item("wan1", "WAN1 down", Severity.CRIT if crit else Severity.OK, "no carrier"),) + tuple(nodes[:2])
    s.publish("net", Snapshot(items=items))
    s.publish("bad", Snapshot(items=nodes[:1]))
    s.tick()
    return s


def info(**kw) -> HeaderInfo:
    d = dict(display_id="desk-1", page_name="overview", page_index=0, page_count=2, now=T0 + 200, timezone="UTC", connected_since=T0 - 90000)
    d.update(kw)
    return HeaderInfo(**d)


def golden_dump(g) -> str:
    out = list(g.text_lines())
    out.append("--- fg")
    out += ["".join(f"{g.fg[y * g.cols + x]:x}" for x in range(g.cols)) for y in range(g.rows)]
    out.append("--- bg")
    out += ["".join(f"{g.bg[y * g.cols + x]:x}" for x in range(g.cols)) for y in range(g.rows)]
    out.append("--- bold")
    out += ["".join(str(g.attrs[y * g.cols + x] & 1) for x in range(g.cols)) for y in range(g.rows)]
    return "\n".join(out) + "\n"


def check_golden(name: str, g) -> None:
    path = GOLDEN / f"{name}.txt"
    got = golden_dump(g)
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail(f"golden {name} did not exist; created, review and re-run")
        return
    assert got == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24)])
@pytest.mark.parametrize("phase", [0, 1])
def test_golden(cols, rows, phase):
    if phase == 1 and cols != 80:
        pytest.skip("phase 1 golden only at 80x24")
    s = mk_store(FakeClock(T0))
    g = render_page(s, "overview", cols, rows, LINUX_BLOCKS, phase, info(now=s.clock()))
    check_golden(f"overview_{cols}x{rows}_p{phase}", g)


# glyphs a stock Terminus console font (Uni2) draws, measured on a Raspberry Pi; anything else shows as a diamond
STOCK_FONT_EXTRA = set("─│┌┐└┘├┤┬┴┼═║╔╗╚╝╠╣╦╩╬░▒█·¦…•↑↓←→▲▼►◄■°±²³µ¼½¾×÷€£¥©®§¶")


@pytest.mark.parametrize("cols,rows", [(240, 67), (80, 24)])
def test_linux_stock_font_glyphs_only(cols, rows):
    """The plain linux profile (a client whose font is not patched) only sends characters a stock font has."""
    s = mk_store(FakeClock(T0))
    g = render_page(s, "overview", cols, rows, LINUX, 0, info(now=s.clock()))
    chars = set("".join(g.text_lines()))
    bad = {c for c in chars if ord(c) > 0x7e and c not in STOCK_FONT_EXTRA and not ("\u00a0" <= c <= "\u024f")}
    assert not bad, sorted(bad)


def test_golden_content_80x24():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "overview", 80, 24, LINUX, 0, info(now=s.clock()))
    lines = g.text_lines()
    assert "TTYWALL" in lines[0] and "page 1/2" in lines[0] and "OVERVIEW" in lines[0]
    assert "desk-1" in lines[-1] and "80x24" in lines[-1]
    text = "\n".join(lines)
    assert "PROBLEMS" in text and "KUBERNETES" in text and "NETWO" in text
    assert "STALE" in text  # source 'old' is stale
    assert "widget error" in text
    assert "SOURCE DELETED" in text or "does not exist" in text
    assert "WAN1 down" in text
    # screen flash: header counters and the footer ALERT marker invert in
    # phase 0 (red bg); the rest of both rows stays steady
    assert g.get(79 - 2, 0)[2] == 1 and g.get(1, 23)[2] == 1 and "ALERT" in lines[-1]
    assert g.get(1, 0)[2] == 0
    g1 = render_page(s, "overview", 80, 24, LINUX, 1, info(now=s.clock()))
    assert g1.get(79 - 2, 0)[2] == 0 and g1.get(1, 23)[2] == 0


def test_flashing_box_border_alternates():
    s = mk_store(FakeClock(T0))
    g0 = render_page(s, "overview", 240, 67, LINUX, 0, info(now=s.clock()))
    g1 = render_page(s, "overview", 240, 67, LINUX, 1, info(now=s.clock()))
    # NETWORK box top-left at logical (0,9): find its corner by char
    dbl = [(x, y) for y in range(67) for x in range(240) if chr(g0.get(x, y)[0]) == "╔"]
    assert dbl
    x, y = dbl[0]
    assert g0.get(x, y)[1:] == (15, 1, 1)  # corner: phase A inverted
    assert g1.get(x, y)[1:] == (9, 0, 1)  # phase B: bright red like the steady edges
    assert g0.get(x + 1, y) == g1.get(x + 1, y)  # edges do not change


@pytest.mark.parametrize("profile", [LINUX, XTERM])
@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24)])
def test_flash_phase_bytes_within_budget(profile, cols, rows):
    """M1: flashing costs < 2 kB/s. Measure the diff between the two phases
    (header clock frozen so only the flash counts) plus a clock tick."""
    s = mk_store(FakeClock(T0))
    assert s.screen_flash()
    i = info(now=s.clock())
    g0 = render_page(s, "overview", cols, rows, profile, 0, i)
    g1 = render_page(s, "overview", cols, rows, profile, 1, i)
    g2 = render_page(s, "overview", cols, rows, profile, 0, info(now=s.clock() + 1))
    flash_only = len(diff(g0, g1, profile))
    per_second = len(diff(g1, g2, profile))
    assert 0 < flash_only < 2048
    assert per_second < 2048


def test_boxes_tile_without_gaps_or_overlap():
    for cols, rows in [(240, 65), (160, 43), (80, 22), (41, 7), (77, 31)]:
        page = parse_page(
            "t",
            {"grid": {"cols": 12, "rows": 12}, "boxes": [
                {"widget": "a.b", "at": [0, 0, 5, 7]}, {"widget": "a.b", "at": [5, 0, 7, 7]},
                {"widget": "a.b", "at": [0, 7, 12, 5]}]},
        )
        cover = [[0] * cols for _ in range(rows)]
        for _, x, y, w, h in box_rects(page, cols, rows):
            for yy in range(y, y + h):
                for xx in range(x, x + w):
                    cover[yy][xx] += 1
        assert all(c == 1 for row in cover for c in row), (cols, rows)


def test_page_parse_defaults():
    p = parse_page("x", {"boxes": [{"widget": "problems"}]})
    assert (p.grid_cols, p.grid_rows) == (12, 12) and p.boxes[0].w == 12


@pytest.mark.parametrize("profile", [LINUX, XTERM, XTERM_ASCII], ids=lambda p: p.name)
@pytest.mark.parametrize("size", [(40, 8), (41, 9), (20, 5), (10, 3), (3, 2), (1, 1), (0, 0), (120, 33)])
def test_small_sizes_never_raise(profile, size):
    s = mk_store(FakeClock(T0))
    for page in ("overview", "second", "nope"):
        for ident in (False, True):
            g = render_page(s, page, *size, profile, 0, info(identify=ident, now=s.clock()))
            assert (g.cols, g.rows) == size


def test_40x8_is_readable():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "overview", 40, 8, LINUX, 0, info(now=s.clock()))
    lines = g.text_lines()
    assert "TTYWALL" in lines[0] and "desk-1" in lines[7]
    assert any("PROBLEMS" in ln for ln in lines)


def test_unknown_page_and_identify():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "nope", 80, 24, XTERM, 0, info(page_name="nope"))
    assert any("not configured" in ln for ln in g.text_lines())
    g = render_page(s, "overview", 80, 24, XTERM, 0, info(identify=True))
    full = XTERM.glyphs.shades[-1]
    assert sum(ln.count(full) for ln in g.text_lines()) > 50
    assert not any("PROBLEMS" in ln for ln in g.text_lines())


def test_ascii_profile_has_only_ascii():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "overview", 80, 24, XTERM_ASCII, 0, info(now=s.clock()))
    assert all(ord(c) < 128 for ln in g.text_lines() for c in ln)


def test_muted_and_flash_off_footer():
    c = FakeClock(T0)
    s = mk_store(c)
    s.mute(30)
    s.set_flashing_enabled(False)
    g = render_page(s, "overview", 160, 45, XTERM, 0, info(now=c(), screen_on=False))
    foot = g.text_lines()[-1]
    assert "MUTED until" in foot and "flash off" in foot and "screen OFF" in foot


# ---- replay and byte budgets -----------------------------------------------------


def test_replay_sequence_equals_target():
    c = FakeClock(T0)
    s = mk_store(c)
    prev = None
    chunks = []
    last = None
    for phase, size in [(0, (160, 45)), (1, (160, 45)), (0, (160, 45)), (1, (160, 45))]:
        c.advance(1)
        g = render_page(s, "overview", *size, LINUX, phase, info(now=c()))
        chunks.append(diff(prev, g, LINUX))
        prev = last = g
    assert replay(LINUX, 160, 45, *chunks) == normalize(last, LINUX)


def test_budget_idle_clock_tick():
    c = FakeClock(T0)
    s = mk_store(c, crit=False)
    s.publish("k8s", Snapshot(items=(), partial=False))
    for sid in ("old", "bad", "net"):
        s.publish(sid, Snapshot(items=()))
    a = render_page(s, "overview", 240, 67, LINUX, 0, info(now=c()))
    c.advance(1)
    b = render_page(s, "overview", 240, 67, LINUX, 0, info(now=c()))
    out = diff(a, b, LINUX)
    assert 0 < len(out) < 40, len(out)


def test_budget_box_flash_phase():
    """One 80x17 box flashing (no screen flash): phase change under 1 kB."""
    c = FakeClock(T0)
    pol = ProblemsPolicy(flash=FlashPolicy(modes={Severity.WARN: "until_ack"}))
    s = Store(clock=c, policy=pol)
    s.pages = {"p": {"grid": {"cols": 3, "rows": 1}, "boxes": [{"widget": "x.t", "at": [0, 0, 1, 1]}]}}
    s.register_source("x", 30, widgets={"t": NodesWidget})
    s.publish("x", Snapshot(items=(Item("a", "a thing", Severity.WARN),)))
    assert s.needs_flash_clock() and not s.screen_flash()
    # 240 cols / 3 = 80 wide; 19 rows - 2 = 17 high
    a = render_page(s, "p", 240, 19, LINUX, 0, info(now=c(), page_name="p"))
    b = render_page(s, "p", 240, 19, LINUX, 1, info(now=c(), page_name="p"))
    out = diff(a, b, LINUX)
    assert 0 < len(out) < 1000, len(out)


def test_budget_screen_flash_phase_240x67():
    c = FakeClock(T0)
    s = mk_store(c)
    a = render_page(s, "overview", 240, 67, LINUX, 0, info(now=c()))
    b = render_page(s, "overview", 240, 67, LINUX, 1, info(now=c()))
    assert len(diff(a, b, LINUX)) < 6000
    assert len(diff(None, a, LINUX)) < 60_000


def test_widget_canvas_is_inner_only():
    """A widget cannot scribble over its border even if it writes past its canvas."""
    c = FakeClock(T0)
    s = mk_store(c)

    class Greedy:
        def __init__(self, o): pass
        def render(self, view, canvas, caps):
            canvas.fill(-5, -5, 500, 500, "X")

    s.register_source("greedy", 30, widgets={"g": Greedy})
    s.publish("greedy", Snapshot())
    s.pages = {"p": {"boxes": [{"widget": "greedy.g", "at": [0, 0, 12, 12]}]}}
    g = render_page(s, "p", 30, 10, XTERM, 0, info(page_name="p", now=c()))
    assert chr(g.get(0, 1)[0]) in "┌┄" or g.get(0, 1)[0] != ord("X")
    assert g.get(0, 1)[0] != ord("X") and g.get(29, 8)[0] != ord("X")


def test_an_empty_page_says_so_instead_of_a_problems_box():
    """A page without boxes is not "too small": it shows a note, not a full-screen PROBLEMS box; the header still
    counts the problems."""
    s = mk_store(FakeClock(T0))
    s.pages = {**PAGES, "empty": {"boxes": []}}
    g = render_page(s, "empty", 80, 24, LINUX, 0, info(now=s.clock()))
    text = "\n".join(g.text_lines())
    assert "page 'empty' has no boxes" in text and "PROBLEMS" not in text
    assert "CRIT 1" in g.text_lines()[0]
