"""M11: themes (17.3), palette sequences, fonts arithmetic (17.4), and the dashboards in the typed config."""

from __future__ import annotations

import pytest

from ttywall.config import ConfigError, build_config
from ttywall.core.dashboards import font_cell, grid_for_font
from ttywall.render import themes as T
from ttywall.render.cells import Grid
from ttywall.render.diff import attach_sequence, detach_sequence, palette_sequence
from ttywall.render.term import LINUX, XTERM


def test_the_built_in_themes_and_the_default():
    assert list(T.BUILTIN) == ["dark16", "light16", "high-contrast", "amber", "green", "red", "colour-blind", "console"]
    assert T.DEFAULT.is_default_palette and T.resolve(None).id == "dark16"
    for t in T.BUILTIN.values():
        assert len(t.palette) == 16 and all(len(c) == 6 for c in t.palette) and t.builtin
    # the monochrome looks really are one hue: amber has no blue at all, green's red channel is always the weakest
    assert all(c[4:] == "00" for c in T.BUILTIN["amber"].palette)
    assert all(int(c[0:2], 16) <= int(c[2:4], 16) for c in T.BUILTIN["green"].palette)


def test_custom_theme_validation():
    ok = {"palette": ["#%02x%02x%02x" % (i * 16, 0, 255 - i * 16) for i in range(16)], "roles": {"crit": 3}, "lines": "single"}
    t = T.theme_from_doc("mine", ok)
    assert t.palette[1] == "1000ef" and t.roles == (("crit", 3),) and t.lines == "single"
    for bad, msg in (({"palette": ["000000"] * 15}, "16"), ({"palette": ["zzzzzz"] * 16}, "palette"),
                     ({"palette": ["000000"] * 16, "roles": {"nope": 1}}, "unknown role"),
                     ({"palette": ["000000"] * 16, "roles": {"crit": 16}}, "0 to 15"),
                     ({"palette": ["000000"] * 16, "lines": "wavy"}, "lines"),
                     ({"palette": ["000000"] * 16, "extra": 1}, "unknown theme field"), ("nope", "object")):
        with pytest.raises(T.ThemeError, match=msg):
            T.theme_from_doc("x", bad)


def test_resolve_prefers_custom_and_never_fails():
    customs = {"dark16": {"palette": ["ffffff"] * 16}, "broken": {"palette": []}}
    assert T.resolve("dark16", customs).palette[0] == "ffffff"
    assert T.resolve("broken", customs) is T.DEFAULT and T.resolve("missing", customs) is T.DEFAULT


def test_role_remap_and_recolour():
    t = T.theme_from_doc("r", {"palette": ["000000"] * 16, "roles": {"crit": 3, "ok": 4}})
    m = t.remap()
    assert m[1] == m[9] == 3 and m[2] == m[10] == 4 and m[7] == 7
    g = Grid(3, 1)
    g.set(0, 0, "a", 9, 1)
    g.set(1, 0, "b", 2, 0)
    g.set(2, 0, "c", 7, 0)
    out = T.recolour(g, m)
    assert [out.fg[i] for i in range(3)] == [3, 4, 7] and out.bg[0] == 3
    assert g.fg[0] == 9  # the original is untouched (it is cached and shared)


def test_profile_for_a_theme():
    amber = T.BUILTIN["amber"]
    p = T.apply_profile(LINUX, amber)
    assert p.palette == amber.palette and p.name == "linux"
    assert T.apply_profile(XTERM, T.DEFAULT).palette is None  # a terminal window is left alone by default
    assert T.apply_profile(XTERM, amber).palette == amber.palette
    from ttywall.render.term import KMSCON

    k = T.apply_profile(KMSCON, amber)  # #85: kmscon has no palette escape, its own palette= holds the colours
    assert k.palette is None and k.name == "kmscon" and b"]4;" not in attach_sequence(k)
    ascii_ = T.theme_from_doc("a", {"palette": ["000000"] * 16, "lines": "ascii"})
    assert T.apply_profile(LINUX, ascii_).glyphs.single.h == "-"
    single = T.theme_from_doc("s", {"palette": ["000000"] * 16, "lines": "single"})
    g = T.apply_profile(LINUX, single).glyphs
    assert g.double == g.single


def test_palette_sequences():
    lin = palette_sequence(T.apply_profile(LINUX, T.BUILTIN["light16"])).decode()
    assert lin.startswith("\x1b]P0f4f1e8") and lin.count("\x1b]P") == 16
    xt = palette_sequence(T.apply_profile(XTERM, T.BUILTIN["light16"])).decode()
    assert xt.startswith("\x1b]4;0;rgb:f4/f1/e8\x1b\\") and xt.count("\x1b]4;") == 16
    assert palette_sequence(XTERM) == b"" and palette_sequence(XTERM, reset=True) == b"\x1b]104\x1b\\"
    assert attach_sequence(XTERM) == b"\x1b[0m\x1b[?25l\x1b[?7l\x1b[2J\x1b[H"  # unchanged for the default
    assert b"\x1b]4;" in attach_sequence(T.apply_profile(XTERM, T.BUILTIN["amber"]))
    assert b"\x1b]104" in detach_sequence(T.apply_profile(XTERM, T.BUILTIN["amber"]))


def test_console_font_grids_match_the_design_table():
    # 17.4: grid at 1920x1080
    px = (1920, 1080)
    assert grid_for_font(px, "Uni2-Terminus16") == (240, 67)
    assert grid_for_font(px, "Uni2-Terminus24x12") == (160, 45)
    assert grid_for_font(px, "Uni2-Terminus32x16") == (120, 33)
    assert grid_for_font(px, "Uni2-Terminus12x6") == (320, 90)
    assert grid_for_font(px, "Uni2-Terminus14") == (240, 77)
    assert grid_for_font(px, "Uni2-Terminus20x10") == (192, 54)
    assert font_cell("Uni2-TerminusBold28x14") == (14, 28)
    assert grid_for_font(px, "lat9w-16") == (240, 67) and font_cell("noname") is None


def test_dashboards_themes_schedules_in_the_config():
    base = {"pages": {"a": {"boxes": []}}, "dashboards": {"d": {"pages": ["a"], "every": "30s", "dwell": {"a": "1m"}}}}
    c = build_config({**base, "displays": {"x": {"dashboard": "d", "font": "Uni2-Terminus16", "theme": "amber",
                                                 "schedules": False}}})
    assert c.dashboards["d"].every == 30 and c.dashboards["d"].dwell == {"a": 60} and c.dashboards["d"].hold_on_problem
    d = c.displays["x"]
    assert (d.dashboard, d.font, d.theme, d.schedules) == ("d", "Uni2-Terminus16", "amber", False)
    assert c.page_names_for("x") == ["a"] and c.page_names_for("unknown") == ["a"]
    for bad, msg in (({"dashboards": {"d": {"pages": ["nope"]}}}, "unknown page"),
                     ({"displays": {"x": {"dashboard": "nope"}}}, "unknown dashboard"),
                     ({"displays": {"x": {"theme": "nope"}}}, "unknown theme"),
                     ({"displays": {"x": {"font": "../etc/passwd"}}}, "pattern|does not match"),
                     ({"themes": {"t": {"palette": []}}}, "palette"),
                     ({"dashboards": {"d": {"pages": []}}}, "non-empty|too short|minItems|\\[\\]")):
        with pytest.raises(ConfigError, match=msg):
            build_config({**base, **bad})


def test_role_slots_default_to_todays_colours():
    from ttywall.render.term import VIRTUAL_DEFAULTS

    for name in ("dark16", "light16", "high-contrast"):
        m = T.BUILTIN[name].remap()
        assert len(m) == 25 and m[:16] == tuple(range(16)) and m[16:] == VIRTUAL_DEFAULTS
    assert T.IDENTITY == T.DEFAULT.remap()
    # a default is seen through the other roles (today's red ack border follows a ``crit`` role) ...
    t = T.theme_from_doc("r", {"palette": ["000000"] * 16, "roles": {"crit": 3}})
    assert t.remap()[16] == 3 and t.remap()[18] == 3
    # ... but a role the theme sets is final
    t = T.theme_from_doc("r", {"palette": ["000000"] * 16, "roles": {"crit": 3, "acked": 5, "bar_empty": 1}})
    assert t.remap()[16] == 5 and t.remap()[22] == 1


def test_acked_flash_and_bars_follow_the_roles():
    from ttywall.render import widgets as W
    from ttywall.render.cells import Canvas

    g = Grid(10, 3)
    c = Canvas(g)
    W.bar(c, 0, 0, 10, 0.5)
    W.spark(c, 0, 1, 5, [1, 2, 3])
    c.put(0, 2, "x", *W.flash_colors(0)[:2])
    t = T.theme_from_doc("r", {"palette": ["000000"] * 16, "roles": {"bar": 4, "bar_empty": 5, "spark": 6, "flash_a": 7,
                                                                       "flash_a_bg": 8}})
    out = T.recolour(g, t.remap())
    assert (out.fg[0], out.fg[9], out.fg[10], out.fg[20], out.bg[20]) == (4, 5, 6, 7, 8)
    from ttywall.render.layout import resolve_virtual

    resolve_virtual(g)
    assert (g.fg[0], g.fg[9], g.fg[10], g.fg[20], g.bg[20]) == (2, 8, 6, 15, 1)


def test_monochrome_and_colour_blind_ack_differs_from_crit():
    for name in ("amber", "green", "colour-blind"):
        t = T.BUILTIN[name]
        m = t.remap()
        assert t.palette[m[16]] != t.palette[m[9]]  # acknowledged is not the crit colour
        assert t.palette[m[17]] != t.palette[m[18]]  # flash A text is readable on its background


def test_plugin_bar_and_spark_use_theme_role_slots():
    from ttywall.plugins._common import bar, spark
    from ttywall.render.term import V_BAR, V_SPARK
    import inspect
    assert inspect.signature(bar).parameters["fg"].default == V_BAR
    assert inspect.signature(spark).parameters["fg"].default == V_SPARK


def test_plugin_bar_maps_the_fine_colour_to_the_bar_roles_and_keeps_state_colours():
    from ttywall.plugins._common import C_GREEN, C_RED, bar
    from ttywall.render.cells import Canvas
    from ttywall.render.term import V_BAR, V_BAR_EMPTY
    g = Grid(10, 2)
    c = Canvas(g, 0, 0, 10, 2, LINUX.glyphs)
    bar(c, 0, 0, 10, 0.5, C_GREEN)
    bar(c, 0, 1, 10, 0.5, C_RED)
    assert [g.fg[i] for i in range(10)] == [V_BAR] * 5 + [V_BAR_EMPTY] * 5
    assert [g.fg[10 + i] for i in range(10)] == [C_RED] * 5 + [V_BAR_EMPTY] * 5


def test_the_red_theme_golden():
    """#799: a problem page drawn with the ``red`` theme: the text and the palette slot of every cell."""
    from pathlib import Path
    import os

    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot, Store
    from ttywall.render.info import HeaderInfo
    from ttywall.render.layout import render_page

    store = Store(clock=lambda: 1_800_000_000.0)
    store.register_source("nas", 30)
    store.publish("nas", Snapshot(items=[Item("disk", "disk full", Severity.CRIT), Item("fan", "fan slow", Severity.WARN)]))
    store.pages = {"p": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}
    th = T.BUILTIN["red"]
    info = HeaderInfo(display_id="d1", page_name="p", page_index=0, page_count=1, now=1_800_000_000.0, timezone="UTC")
    grid = T.recolour(render_page(store, "p", 80, 16, T.apply_profile(LINUX, th), 0, info), th.remap())
    rows = ["palette " + " ".join(th.palette)]
    for y in range(grid.rows):
        a = y * grid.cols
        rows += [grid.row_text(y).rstrip(), "".join(f"{v:x}" for v in grid.fg[a:a + grid.cols])]
    got = "\n".join(rows) + "\n"
    path = Path(__file__).parent.parent / "golden" / "theme_red_80x16.txt"
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(got, encoding="utf-8")
    assert got == path.read_text(encoding="utf-8")
