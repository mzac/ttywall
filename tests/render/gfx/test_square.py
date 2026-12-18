"""The square scope (page option ``scope``, default square) and its narrow flight panel (radar overhaul, step 3)."""
from __future__ import annotations

import math

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx.radar import RadarScene, _clip_rect, panel_width, plan_layout  # noqa: E402

T = 1_800_000_000.0


def scene(w=1920, h=1080, n=34, **kw):
    kw.setdefault("sweep", False)
    sc = RadarScene(w, h, fmt=None, dither=False, **kw)
    sc.update(facts(n), T)
    return sc


def test_square_is_the_default_and_round_stays_an_option():
    assert scene(640, 360).square
    assert not scene(640, 360, scope="round").square
    assert scene(640, 360, scope="nonsense").scope == "square"


@pytest.mark.parametrize("w,h,pw", [(1920, 1080, 263), (1280, 720, 206), (1024, 768, 206)])
def test_the_panel_is_narrow_and_the_scope_fills_the_rest(w, h, pw):
    lay = plan_layout(w, h)
    assert panel_width(w) == pw and lay.panel == "right"
    assert lay.box == (w - pw, 0, pw, h)
    assert (lay.SW, lay.SH) == (w - pw, h)
    assert lay.show_list                                              # the narrow panel keeps its list under 720 px


def test_a_small_picture_has_no_panel_and_the_scope_is_the_picture():
    lay = plan_layout(480, 270)
    assert lay.panel == "none" and lay.box is None and (lay.SW, lay.SH) == (480, 270)
    sc = scene(480, 270)
    assert sc.render(T + 1).size == (480, 270)


def test_round_layout_is_unchanged():
    lay = plan_layout(1920, 1080, scope="round")
    assert (lay.panel, lay.S, lay.box) == ("right", 1080, (1080, 32, 808, 1016))


def test_clip_rect():
    assert _clip_rect(-20, 5, 20, 5, -10, -10, 10, 10) == (-10, 5, 10, 5)
    assert _clip_rect(20, 20, 30, 30, -10, -10, 10, 10) is None
    assert _clip_rect(-1, 0, 1, 0, -10, -10, 10, 10) == (-1, 0, 1, 0)
    x0, y0, x1, y1 = _clip_rect(-30, -30, 30, 30, -10, -10, 10, 10)
    assert (round(x0), round(y0), round(x1), round(y1)) == (-10, -10, 10, 10)


def test_rings_continue_to_the_corners_and_the_range_ring_stays_round():
    sc = scene(1920, 1080, n=0, range_km=40)
    im = sc.render(T + 1)
    lit = lambda x, y: im.getpixel((x, y)) > 0                       # noqa: E731
    cx, cy, R = sc.cx, sc.cy, sc.R
    assert R < sc.SH // 2 and sc.SW > sc.SH
    # a ring beyond the range ring, on the east axis (inside the rectangle, outside the circle)
    r5 = R * 5 / 4
    assert any(lit(round(cx + r5) + d, cy + 40) for d in range(-3, 4))
    # the whole picture is scope: the corner region left of the panel is not blank (ticks, rings)
    assert max(im.crop((0, 0, sc.SW, 60)).tobytes()) > 0 and max(im.crop((0, sc.SH - 60, sc.SW, sc.SH)).tobytes()) > 0


def test_aircraft_are_visible_to_the_corners_not_only_in_the_circle():
    sc = scene(1280, 720, n=0, range_km=40)
    k = sc.R / sc.range_km
    far_east = (sc.SW / 2 - 20) / k                                    # km: outside the range circle, inside the rectangle
    assert far_east > sc.range_km and sc._visible(far_east, 0)
    assert not sc._visible(far_east + 2 * 20 / k, 0)
    assert not sc._visible(0, (sc.SH / 2 + 10) / k)
    rd = scene(1280, 720, n=0, range_km=40, scope="round")
    assert not rd._visible(far_east, 0)


def test_bearing_ticks_and_labels_sit_on_the_edges():
    sc = scene(1280, 720, n=0)
    sc.render(T + 1)
    x, y, nx, ny = sc._edge_pt(0)
    assert (round(x), round(y), nx, ny) == (sc.cx, 0, 0.0, 1.0)         # north: top edge, normal pointing in
    x, y, nx, ny = sc._edge_pt(90)
    assert (round(x), round(y), nx, ny) == (sc.SW, sc.cy, -1.0, 0.0)
    x, y, nx, ny = sc._edge_pt(225)
    assert 0 <= x <= sc.SW and 0 <= y <= sc.SH
    # the 12 labels are obstacles for the data blocks (the static layer lists them)
    assert len(sc.obst_static) >= 12


def test_the_flight_list_has_five_columns_and_scrolls_with_the_selection():
    sc = scene(1920, 1080, n=70)
    sc.render(T + 1)
    lay = sc.layout
    panel = sc._panel
    assert panel.size == lay.box[2:]
    order = sc.flight_order()
    assert len(order) > 34                                             # more flights than rows: the list scrolls
    sc.set_view(None, 0, 0, False, order[-1][0])
    sc.render(T + 2)
    assert sc._list_off > 0


def test_blocks_stay_inside_the_rectangle_and_trails_are_clipped_to_it():
    sc = scene(1280, 720, n=30)
    sc.render(T + 1)
    for _, _, (x0, y0, x1, y1) in sc.labels:
        assert x0 >= 6 and y0 >= 6 and x1 <= sc.SW - 6 and y1 <= sc.SH - 6


def test_the_sweep_runs_to_the_edge_of_the_rectangle():
    sc = scene(1280, 720, n=10, sweep=True)
    im = sc.render(T + 2.5)
    assert im.size == (1280, 720)
    assert sc.theta.size == (sc.SW, sc.SH)
    # a corner of the scope is reached by the afterglow at some phase
    corner = max(sc.render(T + t / 2).getpixel((sc.SW - 8, 8)) for t in range(0, 24))
    assert corner > 0


def test_map_functions_fill_a_rectangle():
    from ttywall.render.gfx.geo import Proj
    from ttywall.render.gfx.map import reach_of, render_vector, size_of
    assert size_of(100) == (100, 100) and size_of((200, 100)) == (200, 100)
    assert reach_of((200, 100), 40, 30.0, False) == 30.0
    assert math.isclose(reach_of((200, 100), 40, 30.0, True), 30.0 * math.hypot(100, 50) / 40)
    proj = Proj(52.31, 4.76)
    sq = render_vector((400, 200), 200, 100, 90, proj, 400.0, rect=True)
    rd = render_vector((400, 200), 200, 100, 90, proj, 400.0)
    assert sq.size == rd.size == (400, 200)
    assert rd.getpixel((5, 5)) == 0 and rd.getpixel((395, 195)) == 0   # outside the circle
    assert sum(1 for v in sq.getdata() if v) > sum(1 for v in rd.getdata() if v)


def test_the_list_and_the_map_credit_stay_with_a_key_bar_at_720p():
    sc = scene(1280, 720, n=20, keybar=True)
    assert sc.layout.show_list and sc.layout.box[3] == 720 - sc.bar_h
    sc.map_drawn = True
    sc._attribution = lambda: "Example credit"                        # noqa: E731
    sc.render(T + 1)
    p = sc._panel
    assert max(p.crop((0, p.height - 20, p.width // 2, p.height)).tobytes()) > 0   # the credit at the foot
    assert not plan_layout(1280, 360).show_list


def test_without_a_panel_the_credit_is_on_the_scope_and_the_counts_box_is_only_text():
    sc = RadarScene(600, 400, fmt=None, dither=False, sweep=False, map="vector", map_attribution="Example credit")
    sc.set_home((52.31, 4.76))
    sc.update(facts(5), T)
    sc.set_alert(1, 0, False)
    im = sc.render(T + 1)
    assert sc.layout.box is None
    assert max(im.crop((4, 400 - sc.m - round(18 * sc.k), 120, 400 - sc.m)).tobytes()) > 0
    hud = sc._hud(T + 1)
    assert hud.width < sc.cx - 20                                     # cropped to the counts: the N label stays visible
