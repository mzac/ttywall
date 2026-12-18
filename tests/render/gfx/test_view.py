"""Zoom, pan, sweep off and the flight list of the graphics radar (docs/INTERFACES.md 16)."""
from __future__ import annotations

import dataclasses
import math

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402
from ttywall.transport.keysession import ZOOM_KM, ZOOM_NM, zoom_step  # noqa: E402

T = 1_800_000_000.0


def scene(w=1280, h=720, n=30, **kw):
    kw.setdefault("scope", "round")
    sc = RadarScene(w, h, fmt=None, dither=False, **kw)
    sc.update(facts(n), T)
    return sc


def test_zoom_steps_walk_the_table_both_ways():
    assert zoom_step(80 * 1.852, 1, "aviation") == pytest.approx(50 * 1.852)
    assert zoom_step(50 * 1.852, -1, "aviation") == pytest.approx(80 * 1.852)
    assert zoom_step(120, 1) == 100 and zoom_step(120, -1) == 150
    assert zoom_step(100, 1) == 50 and zoom_step(100, -1) == 150      # on a step: the neighbour, not itself
    assert zoom_step(ZOOM_KM[0], 1) == ZOOM_KM[0] and zoom_step(ZOOM_KM[-1], -1) == ZOOM_KM[-1]
    assert zoom_step(5 * 1.852, 1, "aviation") == pytest.approx(ZOOM_NM[0] * 1.852)


def test_projection_follows_the_centre_and_range():
    sc = scene()
    e, n = 40.0, 30.0
    x0, y0 = sc._px(e, n)
    sc.set_view(None, 20.0, 10.0, None)       # the centre moves 20 east, 10 north: the point moves left and down
    k = sc.R / sc.range_km
    x1, y1 = sc._px(e, n)
    assert (x1 - x0, y1 - y0) == pytest.approx((-20 * k, 10 * k))
    assert sc._px(20.0, 10.0) == (sc.cx, sc.cy)
    sc.set_view(sc.range_km / 2, 20.0, 10.0, None)
    assert sc._px(e, n)[0] - sc.cx == pytest.approx(20 * 2 * k)


def test_visibility_and_beam_bearing_are_relative_to_the_view_centre():
    sc = scene()
    r = sc.range_km
    assert sc._visible(0.5 * r, 0) and not sc._visible(1.5 * r, 0)
    sc.set_view(None, 1.5 * r, 0.0, None)
    assert sc._visible(1.5 * r, 0.1 * r) and not sc._visible(0, 0)
    # a track due north of the view centre is hit by the beam at bearing 0
    tr = sc.tracks[0]
    tr.ac = dataclasses.replace(tr.ac, e=1.5 * r, n=0.3 * r, gs=-1)
    _, hits = sc._hits(tr, T + 50, sc.period)
    tau = hits[0][0]
    assert (tau / sc.period) % 1.0 == pytest.approx(0.0, abs=0.01) or (tau / sc.period) % 1.0 == pytest.approx(1.0, abs=0.01)


def test_view_changes_the_static_layer_and_text():
    sc = scene()
    a = sc.render(T + 1)
    assert sc.view_text() == "centred"
    sc.set_view(sc.range_km / 2, 0.0, 0.0, None)
    assert ImageChops.difference(a, sc.render(T + 1)).getbbox() is not None
    sc.set_view(None, 0.0, sc.range_km / 4, None)
    assert sc.view_text().startswith("offset ") and sc.view_text().endswith(" N")
    sc.set_view(None, 0.0, 0.0, None)
    assert ImageChops.difference(a, sc.render(T + 1)).getbbox() is None


def test_panned_view_draws_the_receiver_mark_off_centre_and_the_blips_move():
    sc = scene(n=10)
    sc.set_view(sc.range_km / 2, 30.0, 0.0, None)
    sc.render(T)
    rx, ry = sc._px(0, 0)
    assert rx < sc.cx and ry == sc.cy
    assert any(math.hypot(x - sc.cx, y - sc.cy) < sc.R for x, y in [sc._px(t.ac.e, t.ac.n) for t in sc.tracks])


# ---- sweep off ------------------------------------------------------------------------------------------------


def test_sweep_off_gives_the_same_picture_object_between_updates():
    sc = RadarScene(1280, 720, fmt=None, dither=False, sweep=False, scope="round")
    sc.update(facts(30, emergency=None), T)
    a = sc.render(T + 1.0)
    assert sc.render(T + 2.0) is a and sc.render(T + 7.3) is a
    assert not sc.sweeping
    sc.update(facts(30, seed=9, emergency=None), T + 8)           # new data: a new picture
    b = sc.render(T + 8.5)
    assert b is not a and sc.render(T + 9.0) is b


def test_emergency_ring_flashes_while_the_rest_stays_and_the_row_is_pinned():
    sc = scene(sweep=False)
    a = sc.render(T + 2.0).copy()
    b = sc.render(T + 3.0).copy()
    assert ImageChops.difference(a, sc.render(T + 4.0)).getbbox() is None     # two phases, once a second
    diff = ImageChops.difference(a, b).getbbox()
    assert diff is not None
    x, y = sc._px(*next((t.ac.e, t.ac.n) for t in sc.tracks if t.ac.emergency))
    assert diff[0] >= x - 20 and diff[2] <= x + 20 and diff[1] >= y - 20 and diff[3] <= y + 20   # only the ring moves
    assert sc._ordered(sc._shown)[0][0].ac.emergency


def test_sweep_off_has_no_beam_no_afterglow_and_blips_at_their_latest_position():
    on, off = scene(sweep=True), scene(sweep=False)
    a, b = on.render(T + 3), off.render(T + 3)
    assert ImageChops.difference(a, b).getbbox() is not None
    # nothing depends on time: the picture a minute later within the same minute is the same bytes
    assert off.render(T + 3).tobytes() == b.tobytes()
    for tr, hits in off._shown:
        assert hits == [(tr.t_fix, tr.ac.e, tr.ac.n)]


def test_sweep_off_changes_with_alert_clock_and_view():
    sc = scene(sweep=False)
    a = sc.render(T)
    sc.set_alert(1, 0)
    b = sc.render(T)
    assert b is not a
    sc.set_alert(0, 0)
    sc.render(T)
    sc.set_view(None, 0, 0, True)                  # the key turns the sweep on for this display
    assert sc.sweeping
    sc.set_view(None, 0, 0, None)
    assert not sc.sweeping
    sc.set_view(sc.range_km / 2, 0, 0, None)
    assert sc.render(T) is not a


def test_sweep_off_hides_tracks_of_a_source_without_data():
    sc = scene(sweep=False)
    sc.set_no_data(T)
    img = sc.render(T + 5)
    assert sc._shown == []
    assert img is not None


# ---- flight list ------------------------------------------------------------------------------------------------


def _rows(sc):
    sc.render(T)
    return sc._panel


def test_small_list_fits_more_rows_than_normal():
    small, normal = scene(1920, 1080, n=70, list_size="small"), scene(1920, 1080, n=70, list_size="normal")
    assert small.f_row.size < normal.f_row.size and small.row_pad <= normal.row_pad
    assert small.list_small and not normal.list_small

    def listed(sc):
        sc.render(T)
        # rows end where the panel's image is empty: count text lines in the list column
        p = sc._panel.point(lambda v: 255 if v else 0).crop((0, 330, 200, sc._panel.height))
        rows, inrow = 0, False
        for y in range(p.height):
            has = p.crop((0, y, 200, y + 1)).getbbox() is not None
            rows += has and not inrow
            inrow = has
        return rows

    assert listed(small) > listed(normal) * 1.25


def test_list_header_says_n_of_m():
    sc = scene(1920, 1080, n=70)
    a = sc.render(T)
    few = scene(1920, 1080, n=70)
    few.update(facts(5), T)
    assert ImageChops.difference(a, few.render(T)).getbbox() is not None
    assert sc.layout.show_list


def test_default_options():
    sc = scene()
    assert sc.sweeping and sc.list_small and sc.bar_h == 0


def test_ring_labels_keep_quarter_steps_exact():
    from ttywall.render.gfx.radar import ring_text
    assert [ring_text(v) for v in (12.5, 6.25, 2.5, 20.0, 37.5, 1.25)] == ["12.5", "6.25", "2.5", "20", "37.5", "1.25"]
    assert ring_text(37.06) == "37" and ring_text(3.7) == "3.7" and ring_text(112.5) == "112"


def test_without_a_panel_a_zoomed_or_panned_view_is_named_under_the_counts():
    sc = scene(1024, 768)
    assert sc.layout.box is None
    h0 = sc._hud(T).height
    r = sc.base_range_km
    sc.set_view(r / 2, 0.0, r / 2, None)
    sc.render(T + 1)
    hud = sc._hud(T + 1)
    assert hud.height > h0
    assert sc.view_text().startswith("offset ") and sc.view_text().endswith(" NM N")
    # only as wide as its text: the black box never cuts into the scope's rim
    assert sc.m + hud.width < sc.ox + sc.cx - sc.R * 0.6


def test_track_history_stays_inside_a_zoomed_scope():
    """A trail reaching beyond a zoomed or panned view is clipped at the scope's rim (nothing drawn outside it)."""
    from tests.render.gfx.test_gfx import T, facts
    from ttywall.render.gfx.radar import RadarScene, _clip_circle
    assert _clip_circle(-20, 0, 20, 0, 0, 0, 10) == (-10, 0, 10, 0)
    assert _clip_circle(20, 20, 30, 30, 0, 0, 10) is None
    assert _clip_circle(-1, 0, 1, 0, 0, 0, 10) == (-1, 0, 1, 0)
    base = facts(1, emergency=None)
    sc = RadarScene(1280, 720, sweep=False, scope="round")
    sc.update(base, T)
    e, n = sc.tracks[0].ac.e, sc.tracks[0].ac.n
    trails = [v for k in range(12, 0, -1) for v in (0, round(e * (1 - 0.07 * k), 2), round(n * (1 - 0.07 * k), 2))]
    sc.update(dict(base, trails=trails), T)
    sc.set_view(25.0, e * 0.85, n * 0.85, False)
    im = sc.render(T)
    # outside the scope's ring (and its tick marks), left of the scope: the trail would cross here unclipped
    x0 = sc.ox + sc.cx - sc.R - 40
    assert x0 > 0 and max(im.crop((0, 0, int(x0), im.height)).getdata()) == 0


def _with_trails(f: dict) -> dict:
    """Synthetic trails behind each aircraft: 11 points along its track, as a source with trail points sends them."""
    stride = len(f["tracks"]) // f["count"]
    trails = []
    for i in range(f["count"]):
        e, n, _alt, gs, trk = f["tracks"][i * stride:i * stride + 5]
        rad, step = math.radians(trk), max(1.5, gs / 120)
        for k in range(11, 0, -1):
            trails += [i, round(e - math.sin(rad) * step * k, 2), round(n - math.cos(rad) * step * k, 2)]
    return {**f, "trails": trails}


def test_history_dots_and_speed_vectors_do_not_cost_data_blocks():
    f = _with_trails(facts(36, seed=11, range_nm=26, emergency=3))
    sc = RadarScene(1920, 1080, fmt=None, dither=False, sweep=False, range_km=40, scope="round")
    sc.update(f, T)
    sc.render(T + 1)
    emerg = next(tr.key for tr, _ in sc._shown if tr.ac.emergency)
    assert emerg in {k for k, _, _ in sc.labels}             # the emergency always has its block
    bare = RadarScene(1920, 1080, fmt=None, dither=False, sweep=False, range_km=40, scope="round")
    bare.update({k: v for k, v in f.items() if k != "trails"}, T)
    bare.render(T + 1)
    assert len(sc.labels) >= len(bare.labels) - 2             # dots only move blocks, they do not drop them


def test_speed_vector_is_one_minute_and_capped_on_a_zoomed_view():
    sc = scene(sweep=False)
    a = next(tr.ac for tr in sc.tracks if tr.ac.gs >= 300 and not tr.ac.ground and tr.ac.track >= 0)
    x0, y0, x1, y1 = sc._vector(a, 600.0, 300.0)
    ln = math.hypot(x1 - 600.0, y1 - 300.0)
    assert ln == pytest.approx(min(a.gs * 1.852 / 60 * sc.R / sc.range_km, sc.R * 0.35), abs=0.01)
    sc.set_view(5.0)                                          # 5 km: one minute would cross the scope
    x0, y0, x1, y1 = sc._vector(a, 600.0, 300.0)
    assert math.hypot(x1 - 600.0, y1 - 300.0) == pytest.approx(sc.R * 0.35)
