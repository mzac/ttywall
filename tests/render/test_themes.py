"""M11: themes (17.3), palette sequences, fonts arithmetic (17.4), and the dashboards in the typed config."""

from __future__ import annotations

import pytest

from ttywall.config import ConfigError, build_config
from ttywall.core.dashboards import font_cell, grid_for_font
from ttywall.render import themes as T
from ttywall.render.cells import Grid
from ttywall.render.diff import attach_sequence, detach_sequence, palette_sequence
from ttywall.render.term import LINUX, XTERM


def test_five_built_in_themes_and_the_default():
    assert list(T.BUILTIN) == ["dark16", "light16", "high-contrast", "amber", "green", "colour-blind"]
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
