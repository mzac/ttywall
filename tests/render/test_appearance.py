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
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII, profile_for_term

LINUX_BORDERS = profile_for_term("linux", "blocks", ["heavy", "dashed"])  # a client that patched them in (#543)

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


# ---- page and theme defaults, fill role (#535) ----


def _page_store(boxes, page_app=None, sev=Severity.OK):
    s = store_for(boxes, sev=sev, grid=(2, 1))
    if page_app is not None:
        s.pages["p"]["appearance"] = page_app
    return s


def _theme_profile(doc):
    from ttywall.render import themes as T

    return T.apply_profile(XTERM, T.theme_from_doc("t", {"palette": ["000000"] * 16, **doc}))


def _draw(s, profile=XTERM):
    return render_page(s, "p", 80, 8, profile, 0, info(now=s.clock(), page_name="p", page_count=1))


BOXES = [{"widget": "k8s.nodes", "at": [0, 0, 1, 1], "title": "A"},
         {"widget": "k8s.nodes", "at": [1, 0, 1, 1], "title": "B", "appearance": {"border": "double", "title": "left"}}]


def test_defaults_box_over_page_over_theme():
    prof = _theme_profile({"appearance": {"border": "heavy", "title": "center"}})
    top = _draw(_page_store(BOXES), prof).text_lines()[1]
    assert top.startswith("┏") and "┓" in top  # theme default on box A
    assert "╗" in top  # box B's own double border wins
    top = _draw(_page_store(BOXES, {"border": "rounded"}), prof).text_lines()[1]
    assert top.startswith("╭") and "╗" in top  # page over theme, box over page
    assert _draw(_page_store(BOXES, {"border": "rounded"})).text_lines()[1].startswith("╭")
    # the centred title from the theme: A is not at the left edge
    assert _draw(_page_store(BOXES), prof).text_lines()[1][2] != "A"
    check_golden("appearance_defaults_80x8", _draw(_page_store(BOXES, {"border": "rounded"}), prof))


def test_no_defaults_is_unchanged():
    assert _draw(_page_store(BOXES)).text_lines() == _draw(_page_store(BOXES, {})).text_lines()


def test_default_state_still_wins():
    g = _draw(_page_store(BOXES, {"border": "heavy"}, sev=Severity.WARN), _theme_profile({}))
    assert g.fg[80 + 0] == W.C_AMBER


FILL_DOC = {"roles": {"fill": 4, "info": 12}, "palette": ["000000", "aa0000", "00aa00", "aaaa00", "0000aa", "aa00aa", "00aaaa", "cccccc",
                                                "555555", "ff5555", "55ff55", "ffff55", "5555ff", "ff55ff", "55ffff", "ffffff"]}


def test_fill_role():
    from ttywall.render import themes as T
    from ttywall.render.term import V_FILL

    prof = T.apply_profile(XTERM, T.theme_from_doc("t", FILL_DOC))
    rm = T.theme_from_doc("t", FILL_DOC).remap()
    boxes = [{"widget": "k8s.nodes", "at": [0, 0, 1, 1], "title": "A", "appearance": {"fill": True}},
             {"widget": "k8s.nodes", "at": [1, 0, 1, 1], "title": "B"}]
    g = T.recolour(_draw(_page_store(boxes), prof), rm)
    assert g.bg[3 * 80 + 5] == 4 and g.bg[3 * 80 + 45] == 0  # A is filled, B is not
    # a plain render (no theme) shows the background: the role defaults to it
    plain = _draw(_page_store(boxes))
    assert set(plain.bg) <= {0}


def test_fill_keeps_state_background():
    from ttywall.render import themes as T

    prof = T.apply_profile(XTERM, T.theme_from_doc("t", FILL_DOC))
    boxes = [{"widget": "k8s.nodes", "at": [0, 0, 1, 1], "appearance": {"fill": True, "border": "none"}}]
    g = T.recolour(_draw(_page_store(boxes, sev=Severity.WARN), prof), T.theme_from_doc("t", FILL_DOC).remap())
    assert g.bg[80 + 3] == W.C_AMBER and g.bg[3 * 80 + 5] == 4  # the title bar keeps the state, the rest is filled


def test_fill_role_checks():
    from ttywall.render import themes as T

    pal = FILL_DOC["palette"]
    for roles in ({"fill": 9}, {"fill": 7}, {"fill": 0, "text": 0}, {"fill": 4}, {"fill": 6, "info": 12, "spark": 6}):
        with pytest.raises(T.ThemeError):
            T.theme_from_doc("t", {"palette": pal, "roles": roles})
    with pytest.raises(T.ThemeError):
        T.theme_from_doc("t", {"palette": pal, "appearance": {"accent": "cyan"}})
    with pytest.raises(T.ThemeError):
        T.theme_from_doc("t", {"palette": pal, "appearance": {"border": "wavy"}})
    assert T.theme_from_doc("t", {"palette": pal, "appearance": {"border": "rounded"}}).doc()["appearance"] == {"border": "rounded"}


def test_page_default_schema_matches_config():
    from ttywall.config import CONFIG_SCHEMA
    from ttywall.render.appearance import DEFAULT_PROPS

    props = CONFIG_SCHEMA["properties"]["pages"]["additionalProperties"]["properties"]["appearance"]["properties"]
    assert {k: v.get("enum") for k, v in props.items()} == {k: v.get("enum") for k, v in DEFAULT_PROPS.items()}


def test_page_default_is_checked_on_write():
    from ttywall.config import ConfigError, build_config

    with pytest.raises(ConfigError):
        build_config({"pages": {"p": {"appearance": {"border": "wavy"}, "boxes": []}}})


def test_border_glyphs_only_where_the_client_has_them():
    assert profile_for_term("linux", "blocks", []) is LINUX_BLOCKS
    assert profile_for_term("linux", "blocks", "heavy") is LINUX_BLOCKS
    assert profile_for_term("linux", "basic", ["heavy"]) is LINUX
    heavy = profile_for_term("linux", "blocks", ["heavy", "wavy"])
    assert heavy.name == "linux-blocks+heavy" and heavy.glyphs.dashed is None
    for style, corner in (("heavy", "┏"), ("dashed", "╌")):
        assert corner in "\n".join(one({"border": style}, profile=LINUX_BORDERS).text_lines())
        assert corner not in "\n".join(one({"border": style}, profile=LINUX_BLOCKS).text_lines())


@pytest.mark.parametrize("profile", [XTERM, XTERM_ASCII, LINUX, LINUX_BLOCKS, LINUX_BORDERS], ids=lambda p: p.name)
def test_golden_all_styles_240x67(profile):
    """Every border style on one 240x67 page, per profile (#543): the font-dependent fallbacks show here."""
    boxes = [{"widget": "k8s.nodes", "at": [i % 3, i // 3, 1, 1], "title": st.upper(),
              "appearance": {"border": st, "accent": "cyan"}} for i, st in enumerate(STYLES)]
    boxes.append({"widget": "problems", "at": [1, 2, 2, 1], "appearance": {"border": "heavy"}})
    s = store_for(boxes, sev=Severity.WARN, grid=(3, 3))
    g = render_page(s, "p", 240, 67, profile, 0, info(now=s.clock(), page_name="p", page_count=1))
    check_golden(f"appearance_styles_{profile.name}_240x67", g)


def test_double_without_junctions_draws_big_digits_in_single_lines():
    """#543: the larger console fonts have no room for ╠╣╦╩╬; double digits would mix double lines and single ├┤."""
    from ttywall.render.bignum import big_number
    from ttywall.render.cells import Canvas, Grid

    def digits(borders):
        profile = profile_for_term("linux", "blocks", borders)
        grid = Grid(12, 6)
        big_number(Canvas(grid, glyphs=profile.glyphs), 0, 0, "8", 7, style="double")
        return profile.name, "\n".join(grid.text_lines())

    for old in (None, ["heavy", "dashed"], ["rounded", "double", "joints"]):  # old clients, or all glyphs there
        name, text = digits(old)
        assert "╠" in text and "nojoints" not in name
    name, text = digits(["rounded", "double"])
    assert name == "linux-blocks+nojoints" and "├" in text and "═" not in text
