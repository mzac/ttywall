"""Camera pages, ``layout: custom`` (a free layout: ``graphics.grid`` and an ``at`` per camera): validation, the tile
rectangles, the reading-order keyboard picking, the text preview. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.camfakes import gradient  # noqa: E402
from tests.transport.test_camera_control import NOW, KRig, cfg as kcfg  # noqa: E402,F401
from tests.transport.test_camera_pages import CamRig, FakeHub  # noqa: E402,F401
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core.camentry import parse_camera_page, parse_entry, reading_order  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene, custom_rects, tile_rects  # noqa: E402

PORCH = {"camera": "cams/Porch", "at": [8, 0, 4, 4]}
CUSTOM = [{"camera": "cams/Gate", "at": [0, 0, 8, 8]}, PORCH, {"camera": "cams/Yard", "at": [8, 4, 4, 4]}]


def page(cams, **g):
    return {"scene": "cameras", "cameras": cams, "layout": "custom", **g}


def bad(cams, msg, **g):
    with pytest.raises(ValueError) as e:
        parse_camera_page(page(cams, **g), "pages.cams.graphics")
    assert msg in str(e.value), str(e.value)


# ---- validation -------------------------------------------------------------------------------------------------

def test_valid_custom_page_and_defaults():
    ents, grid = parse_camera_page(page(CUSTOM), "g")
    assert grid == (12, 8) and [e.at for e in ents] == [(0, 0, 8, 8), (8, 0, 4, 4), (8, 4, 4, 4)]
    ents, grid = parse_camera_page(page([{"camera": "c/a", "at": [0, 0, 24, 24]}], grid=[24, 24]), "g")
    assert grid == (24, 24)


def test_messages_name_the_entry():
    bad(["cams/Gate", PORCH], "pages.cams.graphics.cameras.0.at: layout custom needs a place")
    bad([{"camera": "cams/Gate", "at": [0, 0, 8, 8]}, {"camera": "cams/Rack"}], "cameras.1.at: layout custom needs")
    bad([{"camera": "cams/Gate", "at": [10, 0, 4, 4]}], "cameras.0.at: outside the 12x8 grid")
    bad([{"camera": "cams/Gate", "at": [0, 6, 4, 3]}], "outside the 12x8 grid")
    bad([{"camera": "cams/Gate", "at": [0, 0, 4, 4]}, {"camera": "cams/Rack", "at": [3, 3, 4, 4]}],
        "cameras.1.at: overlaps the camera at cameras.0.at")
    bad([{"camera": "cams/Gate", "at": [0, 0, 0, 4]}], "cameras.0.at: four whole numbers")
    bad([{"camera": "cams/Gate", "at": [0, 0, 1.5, 4]}], "four whole numbers")
    bad([{"camera": "cams/Gate", "at": [0, 0, 1]}], "four whole numbers")
    bad([{"camera": "cams/Gate", "at": [-1, 0, 1, 1]}], "four whole numbers")
    bad([{"camera": "cams/Gate", "at": [True, 0, 1, 1]}], "four whole numbers")
    bad(CUSTOM, "graphics.grid:", grid=[25, 8])
    bad(CUSTOM, "graphics.grid:", grid=[0, 8])
    bad(CUSTOM, "graphics.grid:", grid=[12])


def test_presets_do_not_need_at_and_ignore_it():
    for layout in ("auto", "2x2", "1+3"):
        ents, _ = parse_camera_page({"scene": "cameras", "layout": layout, "cameras": ["cams/Gate", PORCH]}, "g")
        assert ents[1].at == (8, 0, 4, 4)
    assert parse_entry("cams/Gate").at is None


def test_build_config_checks_the_page():
    def mk(g):
        return build_config({"pages": {"cams": {"boxes": [], "graphics": {"scene": "cameras", **g}}}})
    mk({"layout": "custom", "cameras": CUSTOM, "grid": [12, 8]})
    with pytest.raises(ConfigError, match=r"pages\.cams\.graphics\.cameras\.2\.at: overlaps"):
        mk({"layout": "custom", "cameras": [CUSTOM[0], CUSTOM[1], {"camera": "cams/Yard", "at": [4, 0, 4, 4]}]})
    with pytest.raises(ConfigError, match=r"cameras\.0\.at: layout custom needs"):
        mk({"layout": "custom", "cameras": ["cams/Gate"]})
    with pytest.raises(ConfigError):
        mk({"layout": "custom", "cameras": CUSTOM, "grid": [12, 8, 1]})


# ---- rectangles -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("grid,area", [((12, 8), (4, 28, 1912, 1048)), ((12, 8), (4, 28, 1000, 600)), ((5, 3), (4, 28, 317, 143)),
                                       ((24, 24), (0, 0, 800, 480)), ((1, 1), (4, 28, 256, 100)), ((7, 5), (4, 28, 1913, 1049))])
def test_cells_share_edges_with_the_gap(grid, area):
    cols, rows = grid
    cells = [[c, r, 1, 1] for r in range(rows) for c in range(cols)]
    if cols * rows > 200:
        cells = cells[::7]
    x, y, w, h = area
    rs = custom_rects(cells, grid, x, y, w, h, gap=4)
    for (cx, cy, _, _), (rx, ry, rw, rh) in zip(cells, rs):
        assert rx >= x and ry >= y and rx + rw <= x + w and ry + rh <= y + h and rw > 0 and rh > 0
    by = {(c[0], c[1]): r for c, r in zip(cells, rs)}
    for (cx, cy), (rx, ry, rw, rh) in by.items():
        right = by.get((cx + 1, cy))
        if right and cols * rows <= 200:
            assert right[0] - (rx + rw) in (3, 4, 5) or w // cols < 8       # one gap, +-1 for tiny cells
        if cx == 0:
            assert rx == x
        if cx == cols - 1:
            assert rx + rw == x + w
        if cy == 0:
            assert ry == y
        if cy == rows - 1:
            assert ry + rh == y + h


def test_adjacent_tiles_have_exactly_the_gap_and_bigger_tiles_span_cells():
    rs = custom_rects([[0, 0, 8, 8], [8, 0, 4, 4], [8, 4, 4, 4]], (12, 8), 4, 28, 1912, 1048, gap=4)
    big, a, b = rs
    assert big[0] == 4 and big[1] == 28 and big[1] + big[3] == a[1] + a[3] + (b[1] + b[3] - (a[1] + a[3]))
    assert a[0] - (big[0] + big[2]) == 4                       # exactly the gap between neighbours
    assert b[1] - (a[1] + a[3]) == 4
    assert a[0] + a[2] == 4 + 1912 and b[1] + b[3] == 28 + 1048
    assert a[2] == b[2] and a[3] == b[3] or abs(a[3] - b[3]) <= 1


def test_tile_rects_custom_and_n():
    ats = [[0, 0, 6, 8], [6, 0, 6, 8]]
    assert len(tile_rects("custom", 2, 0, 0, 120, 80, at=ats, grid=(12, 8))) == 2
    assert len(tile_rects("custom", 1, 0, 0, 120, 80, at=ats, grid=(12, 8))) == 1
    assert tile_rects("custom", 2, 0, 0, 120, 80, gap=0, at=ats, grid=(12, 8)) == [(0, 0, 60, 80), (60, 0, 60, 80)]


def test_reading_order():
    es = [parse_entry({"camera": "c/a", "at": [8, 4, 4, 4]}), parse_entry({"camera": "c/b", "at": [0, 0, 8, 8]}),
          parse_entry({"camera": "c/c", "at": [8, 0, 4, 4]}), parse_entry({"camera": "c/d", "at": [0, 8, 4, 2]})]
    assert [e.camera for e in reading_order(es)] == ["b", "c", "a", "d"]    # by (y, x)


# ---- the scene ------------------------------------------------------------------------------------------------------

def test_scene_draws_tiles_at_their_cells_and_leaves_the_rest_black():
    cams = [("cams", "Gate", "Gate"), ("cams", "Porch", "Porch")]
    sc = CameraScene(640, 400, cameras=cams, layout="custom", grid=(4, 4), at=[(0, 0, 2, 4), (2, 0, 1, 1)], captions=False)
    st = []
    for i in range(2):
        s = CameraState()
        s.frame = CameraFrame(gradient(64, 40, i * 50), NOW, (64, 40), 2)
        st.append(s)
    sc.feed(st)
    img = sc.render(NOW)
    (x0, y0, w0, h0), (x1, y1, w1, h1) = sc.rects
    assert x1 > x0 + w0 and w1 < w0 and h1 < h0
    assert img.getpixel((x1 + w1 + 40, y1 + h1 + 40)) == (0, 0, 0)    # an empty cell
    assert img.getpixel((x0 + w0 // 2, y0 + h0 // 2)) != (0, 0, 0)


def test_tiles_smaller_than_the_tile_minimum_stay_in_their_cells():
    """A fine grid on a small picture gives tiles of a few pixels: they never paint over the gap or a neighbour, and a
    narrow tile's caption keeps the name and drops the time."""
    cams = [("c", "a", "Alpha"), ("c", "b", "Bravo")]
    sc = CameraScene(320, 180, cameras=cams, layout="custom", grid=(24, 24), at=[(0, 0, 1, 1), (1, 0, 23, 24)])
    st = []
    for i in range(2):
        s = CameraState()
        s.frame = CameraFrame(gradient(64, 40, 80 + i * 50), NOW, (64, 40), 2)
        st.append(s)
    sc.feed(st)
    img = sc.render(NOW)
    (x0, y0, w0, h0), (x1, y1, w1, h1) = sc.rects
    assert h0 < 8                          # camview draws at least 8 x 8
    for x in range(x0 + w0, x1):           # the gap between the two tiles stays black
        for y in range(y0, y0 + 8):
            assert img.getpixel((x, y)) == (0, 0, 0), (x, y)
    for y in range(y0 + h0, y0 + 12):      # and so does the cell below the tiny tile
        assert img.getpixel((x0, y)) == (0, 0, 0), y
    sc.set_view(0, False)                  # picked with the keyboard: the highlight fits the tiny tile
    img = sc.render(NOW + 1)
    assert img.getpixel((x0, y0)) == (255, 176, 0) and img.getpixel((x0, y0 + h0)) == (0, 0, 0)


def test_narrow_tile_caption_drops_the_time():
    from ttywall.render.gfx import camview
    s = CameraState()
    s.frame = CameraFrame(gradient(64, 40, 10), NOW, (64, 40), 2)
    wide = camview.tile(s, "Driveway", 400, 120, now=NOW)
    narrow = camview.tile(s, "Driveway", 100, 120, now=NOW)
    # the time sits at the right end of the caption bar: bright text there on a wide tile, none on a narrow one
    def bright(img, x0, x1):
        return any(sum(img.getpixel((x, y))) > 540 for x in range(x0, x1) for y in range(120 - 16, 120 - 2))
    assert bright(wide, 400 - 60, 400 - 6) and not bright(narrow, 100 - 20, 100 - 2)


def test_scene_without_at_for_every_camera_shows_the_ones_that_have_it():
    sc = CameraScene(320, 200, cameras=[("c", "a", "A"), ("c", "b", "B")], layout="custom", at=[(0, 0, 6, 8)])
    sc.render(NOW)
    assert len(sc.rects) == 1


# ---- the display: reading-order picking ---------------------------------------------------------------------------

def test_keyboard_picks_in_reading_order_and_full_screen_unchanged(clock):
    cams = [{"camera": "cams/Yard", "at": [8, 4, 4, 4]}, {"camera": "cams/Gate", "at": [0, 0, 8, 8]},
            {"camera": "cams/Porch", "at": [8, 0, 4, 4]}]
    r = KRig(clock, kcfg(cams, g={"layout": "custom", "grid": [12, 8]}))
    r.store.register_source("cams", 60.0)
    r.store.publish("cams", Snapshot(items=(), facts={}))
    r.reg.add(r.v)
    r.go("cams")
    sc = r.scene
    assert sc.layout == "custom" and [c[1] for c in sc.cameras] == ["Gate", "Porch", "Yard"]
    r.key("down")
    assert sc.sel == 0
    r.key("down")
    assert sc.sel == 1 and sc.cameras[sc.sel][1] == "Porch"
    r.key("enter")
    sc.render(NOW)
    assert sc.full and len(sc.rects) == 1 and sc.rects[0][2] > 200
    assert ("cams", "Porch") in {(s, c) for s, c, _ in r.hub.wanted}
    r.key("enter", "esc")
    assert r.v.cam_count == 3 and r.v.cam_tiles == 3


def test_text_preview_draws_labelled_tiles_at_the_places():
    from ttywall.core.state import Store
    from ttywall.render.info import HeaderInfo
    from ttywall.render.layout import render_page
    from ttywall.render.term import XTERM

    store = Store()
    store.pages = {"cams": {"boxes": [], "graphics": {
        "scene": "cameras", "layout": "custom", "grid": [12, 8],
        "cameras": [{"camera": "cams/Gate", "label": "Driveway", "at": [0, 0, 6, 8]}, {"camera": "cams/Porch", "label": "Porch", "at": [6, 0, 6, 4]},
                    {"camera": "cams/Yard", "label": "Draft"}]}}}
    store.register_source("cams", 60.0)
    info = HeaderInfo(display_id="d1", page_name="cams", page_index=0, page_count=1, now=NOW, timezone="UTC",
                      connected_since=None, screen_on=True, camera_tiles=True)
    lines = render_page(store, "cams", 80, 24, XTERM, 0, info).text_lines()
    text = "\n".join(lines)
    assert "Driveway" in text and "Porch" in text and "Draft" not in text and "[camera]" in text
    row = next(l for l in lines if "Driveway" in l)
    assert row.index("Porch") > row.index("Driveway") + 30      # the second tile is in the right half
