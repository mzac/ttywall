"""Graphics scenes take their accent colours from the display's theme (#404); the default look stays pixel-identical."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from ttywall.render import themes  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene  # noqa: E402
from ttywall.render.gfx.palette import AMBER, CYAN, RED  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

CUSTOM = themes.theme_from_doc("t404", {"title": "T", "palette": list(themes.DEFAULT.palette),
                                        "roles": {"crit": 13, "warn": 12, "flash_a_bg": 14, "flash_b": 6}})


def test_default_theme_has_no_scene_colours():
    assert themes.DEFAULT.scene_colours() == ()
    assert themes.BUILTIN["dark16"].scene_colours() == ()


def test_custom_theme_names_scene_colours():
    d = dict(CUSTOM.scene_colours())
    assert d["crit"] != (235, 64, 52) and set(d) == {"crit", "warn", "flash_hi", "flash_lo"}
    assert "flash_hi" in d and "flash_lo" in d
    assert "flash_hi" not in dict(themes.BUILTIN["light16"].scene_colours())   # flash roles only when the theme sets them


def test_light_theme_colours_stay_visible():
    for _, c in themes.BUILTIN["light16"].scene_colours():
        assert 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] >= 109


def _px(sc, t=1000.0):
    return sc.render(t).tobytes()


def test_dark16_pictures_unchanged():
    tc = themes.DEFAULT.scene_colours()
    a, b = CameraScene(640, 400, cameras=[("c", "a", "Gate")]), CameraScene(640, 400, cameras=[("c", "a", "Gate")], tc=tc)
    for s in (a, b):
        s.set_alert(1, 0)
    assert _px(a) == _px(b)
    r1, r2 = RadarScene(1280, 720, sweep=False, fmt=None), RadarScene(1280, 720, sweep=False, fmt=None, tc=tc)
    assert r1.palette() == r2.palette() and _px(r1) == _px(r2)
    c1, c2 = make_scene("clock", 800, 480, fmt="rgb565"), make_scene("clock", 800, 480, fmt="rgb565", tc=tc)
    for s in (c1, c2):
        s.set_alert(1, 0, flash=False)
    assert _px(c1) == _px(c2)


def test_custom_theme_changes_the_pictures():
    tc = CUSTOM.scene_colours()
    cols = dict(tc)
    cam = CameraScene(640, 400, cameras=[("c", "a", "Gate")], tc=tc)
    cam.set_alert(1, 0, flash=False)
    assert cam._border_colour(0) == cols["flash_hi"]
    cam.set_alert(1, 0, flash=True)
    assert cam._border_colour(1) == cols["flash_lo"]
    clk = make_scene("clock", 800, 480, fmt="rgb565", tc=tc)
    clk.set_alert(0, 2, flash=False)
    assert clk._border_colour(0) == cols["warn"]
    pal0 = RadarScene(1280, 720, sweep=False, fmt=None).palette()
    pal = RadarScene(1280, 720, sweep=False, fmt=None, tc=tc).palette()
    assert pal != pal0
    o = 3 * (RED + 3)
    assert tuple(pal[o:o + 3]) == cols["crit"]
    assert pal[3 * AMBER:3 * (AMBER + 4)] != pal0[3 * AMBER:3 * (AMBER + 4)]
    assert "cyan" not in cols                                        # the theme leaves cyan as dark16 has it
    assert pal[3 * CYAN:3 * (CYAN + 4)] == pal0[3 * CYAN:3 * (CYAN + 4)]


def test_theme_without_accent_changes_keeps_scene_colours():
    bar_only = themes.theme_from_doc("bar", {"title": "B", "palette": list(themes.DEFAULT.palette), "roles": {"bar": 12}})
    assert bar_only.scene_colours() == ()
    crit_only = themes.theme_from_doc("c", {"title": "C", "palette": list(themes.DEFAULT.palette), "roles": {"crit": 13}})
    assert [n for n, _ in crit_only.scene_colours()] == ["crit"]
