"""Per-box appearance (#92): border styles with glyph fallbacks, accent, title placement, padding, state wins."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, NodesWidget, check_golden, info
from ttywall.core.pageoptions import check_pages, clean_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import widgets as W
from ttywall.render.appearance import check_appearance, parse_appearance
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII

STYLES = ("single", "double", "heavy", "rounded", "ascii", "dashed", "none")


def store_for(boxes, *, sev=Severity.OK, grid=(1, 1)) -> Store:
    s = Store(clock=FakeClock(T0))
    s.pages = {"p": {"grid": {"cols": grid[0], "rows": grid[1]}, "boxes": boxes}}
    s.register_source("k8s", 30, widgets={"nodes": NodesWidget})
    s.publish("k8s", Snapshot(items=(Item("node1", "node1", Severity.OK, labels={"cpu": "10%", "mem": "40%"}),
                                     Item("pv", "pv-1", sev, "degraded" if sev is not Severity.OK else ""))))
    s.tick()
    return s


def one(app, *, sev=Severity.OK, profile=XTERM, phase=0, cols=40, rows=8, title="NODES"):
    box = {"widget": "k8s.nodes", "at": [0, 0, 1, 1], "title": title}
    if app is not None:
        box["appearance"] = app
    s = store_for([box], sev=sev)
    return render_page(s, "p", cols, rows, profile, phase, info(now=s.clock(), page_name="p", page_count=1))


@pytest.mark.parametrize("style", STYLES)
def test_golden_style_40x8(style):
    check_golden(f"appearance_{style}_40x8", one({"border": style, "accent": "cyan"}))


@pytest.mark.parametrize("style", ["rounded", "heavy", "dashed"])
def test_fallback_on_stock_console(style):
    g = one({"border": style})
    lg = one({"border": style}, profile=LINUX)
    single = one({"border": "single"}, profile=LINUX)
    if style == "rounded":
        assert "╭" in "\n".join(g.text_lines())
        assert "╭" in "\n".join(one({"border": style}, profile=LINUX_BLOCKS).text_lines())
    assert "\n".join(lg.text_lines()) == "\n".join(single.text_lines())
    check_golden(f"appearance_{style}_linux_40x8", lg)


def test_ascii_border_on_any_profile():
    text = "\n".join(one({"border": "ascii"}, profile=LINUX).text_lines())
    assert "+-" in text and "┌" not in text


def test_title_options():
    centre = one({"title": "center"}, title="X")
    row = centre.text_lines()[1]
    assert row.index("X") == (40 - 3) // 2 + 1 or abs(row.index("X") - 20) <= 2
    hidden = one({"title": "hidden"})
    assert "NODES" not in hidden.text_lines()[1]
    assert "ok" in hidden.text_lines()[1]  # the state tag stays
    off = one({"title": "hidden", "state_tag": False})
    assert off.text_lines()[1].strip("┌─┐ ") == ""
    assert "NODES" in one(None).text_lines()[1]


def test_padding():
    plain = one({"border": "single"}).text_lines()
    pad = one({"border": "single", "padding": 1}).text_lines()
    assert plain[3].startswith("│") and plain[3][1] != " "
    assert pad[2].strip("│ ") == "" and pad[3][1] == " "


def test_state_wins_colour_and_tag():
    g = one({"border": "rounded", "accent": "green"}, sev=Severity.WARN)
    assert g.fg[1 * 40 + 0] == W.C_AMBER  # the corner
    assert "warn" in g.text_lines()[1]
    hid = one({"state_tag": False, "title": "hidden"}, sev=Severity.WARN)
    assert "warn" in hid.text_lines()[1]  # never hidden while something is wrong


def test_crit_flashes_with_any_style():
    a, b = one({"border": "heavy"}, sev=Severity.CRIT, phase=0), one({"border": "heavy"}, sev=Severity.CRIT, phase=1)
    assert a.text_lines()[1][0] == "┏" and a.fg[40] != b.fg[40]
    n0, n1 = one({"border": "none"}, sev=Severity.CRIT, phase=0), one({"border": "none"}, sev=Severity.CRIT, phase=1)
    assert (n0.fg[40], n0.bg[40]) != (n1.fg[40], n1.bg[40])


def test_border_none_title_bar():
    calm = one({"border": "none"})
    assert calm.text_lines()[1].startswith(" NODES")
    warn = one({"border": "none"}, sev=Severity.WARN)
    assert warn.bg[40 + 3] == W.C_AMBER and "warn" in warn.text_lines()[1]
    assert one({"border": "none", "title": "hidden", "state_tag": False}).text_lines()[1].startswith("NODE ")  # the widget gets the row


def test_default_without_appearance_is_unchanged():
    assert one(None).text_lines() == one({}).text_lines()
    assert one(None, sev=Severity.CRIT).text_lines() == one({}, sev=Severity.CRIT).text_lines()


def test_checks():
    assert check_appearance({"border": "rounded", "padding": 1, "state_tag": False}) == []
    bad = check_appearance({"border": "wavy", "padding": 2, "colour": "x", "state_tag": "yes", "accent": "pink"})
    assert len(bad) == 5 and all("wavy" not in m for _, m in bad)
    assert check_pages({"p": {"boxes": [{"widget": "note", "at": [0, 0, 1, 1], "appearance": {"border": "x"}}]}}, {})
    assert parse_appearance({"border": "x"}).border is None
    cleaned = clean_pages({"p": {"boxes": [{"widget": "note", "at": [0, 0, 1, 1],
                                            "appearance": {"border": "x", "accent": "cyan"}}]}}, {})
    assert cleaned["p"]["boxes"][0]["appearance"] == {"accent": "cyan"}


def test_golden_full_page():
    boxes = [
        {"widget": "k8s.nodes", "at": [0, 0, 1, 1], "title": "ROUNDED", "appearance": {"border": "rounded", "accent": "cyan"}},
        {"widget": "k8s.nodes", "at": [1, 0, 1, 1], "title": "HEAVY", "appearance": {"border": "heavy", "title": "center", "padding": 1}},
        {"widget": "k8s.nodes", "at": [0, 1, 1, 1], "title": "BAR", "appearance": {"border": "none"}},
        {"widget": "problems", "at": [1, 1, 1, 1], "appearance": {"border": "dashed", "accent": "magenta", "state_tag": False}},
    ]
    s = store_for(boxes, sev=Severity.WARN, grid=(2, 2))
    g = render_page(s, "p", 120, 30, XTERM, 0, info(now=s.clock(), page_name="p", page_count=1))
    check_golden("appearance_page_120x30", g)


def test_acked_keeps_its_tag_and_widget_colour_wins():
    from ttywall.render.appearance import draw_frame
    from ttywall.render.cells import Canvas, Grid

    app = parse_appearance({"state_tag": False, "accent": "green"})
    g = Grid(30, 4)
    draw_frame(Canvas(g, glyphs=XTERM.glyphs), app, W.border_style(W.BoxState.ACKED, 0), "T", "1 acked")
    assert "1 acked" in g.text_lines()[0]  # an acknowledged box is not calm: its tag stays
    g = Grid(30, 4)
    draw_frame(Canvas(g, glyphs=XTERM.glyphs), app, W.border_style(W.BoxState.CALM, 0), "MESSAGES", "1", W.C_RED)
    assert g.fg[0] == W.C_RED  # the messages box's severity colour is not replaced by the accent
