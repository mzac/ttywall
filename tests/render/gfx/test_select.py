"""The look of a selected flight on the graphics radar (docs/INTERFACES.md 16): ring, full label, trail, list row."""
from __future__ import annotations

import math

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx.palette import AMBER  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

T = 1_800_000_000.0


def scene(w=1920, h=1080, n=20, **kw):
    kw.setdefault("sweep", False)
    kw.setdefault("scope", "round")
    sc = RadarScene(w, h, fmt=None, dither=False, keybar=True, **kw)
    fx = facts(n)
    fx["trails"] = []
    sc.update(fx, T)
    return sc


def count(im, box, lo, hi=255):
    return sum(1 for v in im.crop(box).getdata() if lo <= v <= hi)


def test_ring_is_drawn_around_the_selected_aircraft_only():
    sc = scene()
    plain = sc.render(T + 1)
    key, _ = sc.flight_order()[3]
    sc.set_view(None, 0, 0, None, key, False)
    sel = sc.render(T + 1)
    tr = next(t for t in sc.tracks if t.key == key)
    x, y = sc._px(tr.ac.e, tr.ac.n)
    rr = max(16.0, sc.R / 30)
    ring = (int(x - rr - 4), int(y - rr - 4), int(x + rr + 4), int(y + rr + 4))
    assert count(plain, ring, AMBER + 3, AMBER + 3) == 0
    assert count(sel, ring, AMBER + 3, AMBER + 3) > 40          # a bright ring (the accent's top level)
    # a point on the ring itself
    assert sel.getpixel((round(x + rr), round(y))) >= AMBER + 2 or sel.getpixel((round(x), round(y - rr))) >= AMBER + 2
    # other aircraft keep their look: the difference stays near the selected one, its label and the panel row
    diff = ImageChops.difference(plain, sel).getbbox()
    assert diff is not None
    sc.set_view(None, 0, 0, None, "", False)
    assert ImageChops.difference(plain, sc.render(T + 1)).getbbox() is None


def test_the_selected_flight_has_a_full_three_line_label():
    sc = scene(n=12)
    sc.render(T + 1)
    key, _ = sc.flight_order()[2]
    sc.set_view(None, 0, 0, None, key, False)
    sc.render(T + 1)
    lab = {k: lines for k, lines, _ in sc.labels}
    assert lab[key] == 3
    assert all(v <= 2 for k, v in lab.items() if k != key)
    tr = next(t for t in sc.tracks if t.key == key)
    line = sc._sel_line(tr.ac, (tr.ac.e, tr.ac.n))
    assert line.startswith("SQK ") and " nm " in line and line.endswith("\u00b0")
    d = math.hypot(tr.ac.e, tr.ac.n) / 1.852
    assert f"{d:.1f}" in line
    # the label is bright (the accent), not the usual grey-green ramp
    _, _, box = next(l for l in sc.labels if l[0] == key)
    im = sc.render(T + 1)
    assert count(im, tuple(int(v) for v in box), AMBER + 2) > 30


def test_the_trail_of_the_selected_flight_is_brighter():
    sc = RadarScene(1920, 1080, fmt=None, dither=False, sweep=False, labels=False)
    fx = facts(1, emergency=None)
    t = fx["tracks"]
    e, n = t[0], t[1]
    fx["trails"] = [v for i in range(10) for v in (0, round(e - 30 + i * 3, 1), round(n - 20 + i * 2, 1))]
    sc.update(fx, T)
    assert sc.tracks[0].trail
    plain = sc.render(T)
    sc.set_view(None, 0, 0, None, sc.tracks[0].key, False)
    sel = sc.render(T)
    x, y = sc._px(sc.tracks[0].ac.e, sc.tracks[0].ac.n)
    box = (int(x - 120), int(y - 90), int(x + 120), int(y + 90))
    assert count(sel, box, 110, 239) > count(plain, box, 110, 239) + 20


def test_the_selected_row_of_the_list_is_in_reverse():
    sc = scene(n=14)
    sc.render(T + 1)
    p0 = sc._panel.copy()
    key, _ = sc.flight_order()[2]
    sc.set_view(None, 0, 0, None, key, False)
    sc.render(T + 1)
    p1 = sc._panel
    bright0, bright1 = count(p0, (0, 0, p0.width, p0.height), 190), count(p1, (0, 0, p1.width, p1.height), 190)
    assert bright1 > bright0 + 2000                            # a filled bar behind the row
    ys = [y for y in range(p1.height) if count(p1, (0, y, p1.width, y + 1), 190) > p1.width * 0.6]
    assert len(ys) > 12                                        # it spans most of the panel width


def test_the_list_scrolls_to_keep_the_selection_visible():
    sc = scene(1280, 800, n=60)
    sc.render(T + 1)
    order = [k for k, _ in sc.flight_order()]
    assert sc.layout.show_list
    sc.set_view(None, 0, 0, None, order[0], False)
    sc.render(T + 1)
    assert sc._list_off == 0
    sc.set_view(None, 0, 0, None, order[45], False)
    sc.render(T + 1)
    off = sc._list_off
    assert 0 < off <= 45
    H = sc.layout.box[3]
    sc.set_view(None, 0, 0, None, order[44], False)
    sc.render(T + 1)
    assert sc._list_off == off                                  # a row still in view: the list stays
    sc.set_view(None, 0, 0, None, order[3], False)
    sc.render(T + 1)
    assert sc._list_off == 3 or sc._list_off < off
    sc.set_view(None, 0, 0, None, "", False)
    sc.render(T + 1)
    assert sc._list_off == 0 and H > 0


def test_a_selection_gives_a_new_picture_with_the_sweep_off_and_on():
    for sweep in (False, True):
        sc = scene(sweep=sweep)
        a = sc.render(T + 1)
        sc.set_view(None, 0, 0, None, sc.flight_order()[0][0], False)
        assert ImageChops.difference(a, sc.render(T + 1)).getbbox() is not None


def test_follow_text_in_the_view_row_and_the_no_panel_hud():
    sc = scene(1024, 768, n=8)
    sc.render(T)
    key, _ = sc.flight_order()[0]
    sc.set_view(None, 0, 0, None, key, True)
    sc.render(T)
    assert sc.view_text().startswith("following ")
    assert sc.layout.panel == "none" and sc._panel is not None


def test_a_tile_map_moves_with_a_follow_step_instead_of_blinking_off():
    """While the tiles of the new centre are fetched, the last picture is shown moved to it (same range only)."""
    import threading

    from PIL import Image

    sc = RadarScene(640, 640, fmt=None, dither=False, sweep=False, range_km=50, map="tiles",
                    map_tiles="https://tiles.example.net/{z}/{x}/{y}.png")
    sc._home = (51.0, -1.0)
    rk = round(sc.range_km, 3)
    base = ("tiles", rk, sc._home, sc.map_brightness, sc.map_airports)
    pic = Image.new("L", (sc.S, sc.S), 0)
    pic.paste(90, (sc.cx - 5, sc.cy - 5, sc.cx + 5, sc.cy + 5))         # a mark at the old centre
    sc._map_img = ((*base, 0.0, 0.0), pic)

    class Pending:
        done = threading.Event()
    sc.view_de, sc.view_dn = 2.0, 0.0                                    # the view moved 2 km east
    sc._jobs[(*base, 2.0, 0.0)] = Pending()
    img = sc._map_layer()
    assert img is not None
    k = sc.R / sc.range_km
    assert img.getpixel((round(sc.cx - 2.0 * k), sc.cy)) == 90           # the mark moved west on the picture
    assert img.getpixel((sc.cx + 3, sc.cy)) == 0
    assert sc._map_layer() is img                                        # computed once per view
    sc._map_img = ((base[0], rk * 2, *base[2:], 0.0, 0.0), pic)          # another range: no stand-in
    sc._stand = None
    assert sc._map_layer() is None


@pytest.mark.parametrize("size", [dict(w=1920, h=1080), dict(w=1920, h=1080, scope="square")])
def test_list_order_is_the_rows_as_drawn(size):
    """The F-keys count the list on screen (#443): a scrolled list from its top row, the emergency pinned first."""
    sc = scene(n=80, **size)
    sc.render(T + 1)
    order = sc.flight_order()
    rows = sc.list_order()
    assert 9 <= len(rows) < len(order) and rows == order[:len(rows)]
    sc.set_view(None, 0, 0, None, order[-1][0], False)
    sc.render(T + 1)
    rows = sc.list_order()
    assert rows[0] == order[0] and rows[-1] == order[-1] and rows[1] != order[1]
