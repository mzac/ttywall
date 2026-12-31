"""The photo layouts with several photos (#905): collage, polaroids and filmstrip, on wide and upright screens."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from ttywall.core import photoopts, photowall as W  # noqa: E402
from ttywall.core.photos import PhotoFrame, PhotoState, Tile  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.plugins.base import Photo  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx.photos import PAPER, WALL_BG, compose_collage, filmstrip_areas, print_places  # noqa: E402
from ttywall.web.gfxpreview import _PlaceholderPhotos  # noqa: E402

T = 1_798_622_640.0
COLOURS = [(200, 40, 40), (40, 200, 40), (40, 40, 200), (200, 200, 40), (40, 200, 200), (200, 40, 200)]
SCREENS = [(1920, 1080), (1080, 1920), (1440, 1080), (640, 360), (360, 640)]


def tile(n, size=(900, 600), box=None, serial=None):
    return Tile(Image.new("RGB", size, COLOURS[n]), Photo(f"p{n}", taken=1718000000.0 + n * 3e6),
                n + 1 if serial is None else serial, n, box)


def wall(kind, n, w, h, seq=1, sizes=None):
    tiles = [tile(i, (sizes or {}).get(i, (900, 600))) for i in range(n)]
    if kind == "collage" and n > 1:
        boxes = W.arrange(tuple(t.image.size for t in tiles), round(w / h, 2))[0]
        tiles = [replace(t, box=b) for t, b in zip(tiles, boxes)]
    if kind == "filmstrip":
        return PhotoFrame(Image.new("RGB", (1500, 1000), COLOURS[0]), Photo("big", taken=1718000000.0), seq,
                          wall=kind, tiles=tuple(tiles[1:]))
    return PhotoFrame(tiles[0].image, tiles[0].photo, seq, wall=kind, tiles=tuple(tiles))


def scene(kind, w, h, frame, fmt="xrgb8888", **kw):
    sc = gfx.make_scene("photos", w, h, fmt=fmt, source="album", tz="UTC", layout=kind, **kw)
    sc.set_data(SourceView("album", (), {}, SourceStatus(state=SourceState.FRESH, last_ok=T), T))
    sc.set_photos(PhotoState(frame, 12, 3))
    return sc


def changed(a, b):
    return ImageChops.difference(a, b).getbbox()


@pytest.mark.parametrize("w,h", SCREENS)
@pytest.mark.parametrize("kind", W.WALLS)
def test_every_wall_draws_with_one_to_all_places_taken(kind, w, h):
    for n in range(1, W.PLACES[kind] + (2 if kind == "filmstrip" else 1)):
        for hf in ("none", "date"):
            out = scene(kind, w, h, wall(kind, n, w, h), caption=hf, night_from="00:00", night_to="00:01").render(T)
            assert out.size == (w, h) and max(out.convert("L").getextrema()) > 60      # a photo is on it


def test_a_collage_fills_the_screen_and_one_tile_changes_alone():
    frame = wall("collage", 5, 1920, 1080)
    sc = scene("collage", 1920, 1080, frame)
    a = sc.render(T).copy()
    assert a.getpixel((2, 2)) != WALL_BG
    boxes = []
    for t in frame.tiles:
        x, y, bw, bh = t.box
        boxes.append((round(x * 1920), round(y * 1080), round((x + bw) * 1920), round((y + bh) * 1080)))
    assert sum((r - x) * (b - y) for x, y, r, b in boxes) > 0.97 * 1920 * 1080        # edge to edge
    tiles = list(frame.tiles)
    tiles[2] = replace(tiles[2], image=Image.new("RGB", (900, 600), (9, 9, 9)))
    sc.set_photos(PhotoState(replace(frame, tiles=tuple(tiles), seq=2), 12, 4))
    x0, y0, x1, y1 = changed(a, sc.render(T))
    bx0, by0, bx1, by1 = boxes[2]
    assert x0 >= bx0 and y0 >= by0 and x1 <= bx1 and y1 <= by1


def test_a_photo_that_would_lose_too_much_is_whole_in_its_tile():
    tiles = (tile(0, (600, 900), (0.0, 0.0, 1.0, 1.0)), tile(1, (900, 600), (0.0, 0.0, 0.1, 0.1)))
    frame = PhotoFrame(tiles[0].image, tiles[0].photo, 1, wall="collage", tiles=tiles)
    out = scene("collage", 640, 360, frame).render(T)
    assert out.getpixel((320, 180)) == COLOURS[0] and out.getpixel((620, 180))[0] < 130      # its blur beside it


def test_the_drawn_arrangements():
    three = ((957, 1440), (1440, 956), (1440, 725))
    boxes, worst = W.arrange(three, 1.78)
    assert round(worst, 2) == 0.15
    assert boxes[0][0] == 0 and boxes[0][3] == 1.0                    # the upright one has the left side
    assert W.arrange(((900, 600),) * 5, 0.56)[1] < 0.25


def test_one_print_changes_and_the_others_stay():
    frame = wall("polaroids", 4, 1920, 1080)
    sc = scene("polaroids", 1920, 1080, frame)
    a = sc.render(T).copy()
    tiles = list(frame.tiles)
    tiles[0] = replace(tiles[0], image=Image.new("RGB", (900, 600), (9, 9, 9)))
    sc.set_photos(PhotoState(replace(frame, tiles=tuple(tiles), seq=2), 12, 4))
    b = sc.render(T)
    box = changed(a, b)
    cx, cy, _angle, pw = print_places(4, 1920, 1080)[0]
    assert box[0] > cx - pw * 0.6 and box[2] < cx + pw * 0.6 and box[1] > cy - pw * 0.7 and box[3] < cy + pw * 0.7
    assert len(sc._prints) == 4


def test_the_print_has_an_empty_border_unless_the_date_is_asked_for():
    frame = wall("polaroids", 1, 1920, 1080)
    plain = scene("polaroids", 1920, 1080, frame).render(T)
    dated = scene("polaroids", 1920, 1080, frame, caption="date").render(T)
    cx, cy, _angle, pw = print_places(1, 1920, 1080)[0]
    border = (round(cx - pw * 0.3), round(cy + pw * 0.41), round(cx + pw * 0.3), round(cy + pw * 0.53))
    assert len(plain.crop(border).getcolors(100_000)) <= 3 and len(dated.crop(border).getcolors(100_000)) > 10
    assert max(abs(a - b) for a, b in zip(plain.getpixel(((border[0]), border[1])), PAPER)) <= 2


@pytest.mark.parametrize("n,w,h", [(n, w, h) for n in (1, 2, 3, 4) for w, h in SCREENS])
def test_prints_lie_on_the_table(n, w, h):
    places = print_places(n, w, h)
    assert len(places) == n
    for cx, cy, _angle, pw in places:
        assert pw / 2 < cx < w - pw / 2 and pw * 0.6 < cy < h - pw * 0.6


def test_the_filmstrip_as_drawn():
    big, places = filmstrip_areas(1920, 1080)
    assert big == (0, 0, 1598, 1080) and places[0] == (1608, 0, 312, 208) and places[4][1] + places[4][3] == 1080
    big, places = filmstrip_areas(1080, 1920)
    assert big == (0, 0, 1080, 1598) and places[0] == (0, 1608, 208, 312)
    out = scene("filmstrip", 1920, 1080, wall("filmstrip", 3, 1920, 1080)).render(T)
    assert out.getpixel((800, 540)) == COLOURS[0]
    assert out.getpixel((1700, 100)) == tuple(round(v * 0.8) for v in COLOURS[1])       # quieter than the large one
    assert out.getpixel((1700, 1000)) == WALL_BG                                         # a short strip: dark below


@pytest.mark.parametrize("kind", W.WALLS)
def test_on_16_bit_the_photos_are_not_dithered_and_an_unchanged_screen_is_the_same(kind):
    frame = wall(kind, 4, 1920, 1080)
    a = scene(kind, 1920, 1080, frame, "rgb565").render(T)
    b = scene(kind, 1920, 1080, frame, "rgb565").render(T)
    assert changed(a, b) is None                                     # the table's grain is the same every time
    plain = scene(kind, 1920, 1080, frame).render(T)
    if kind == "polaroids":
        cx, cy, _angle, _pw = print_places(4, 1920, 1080)[3]
        point = (round(cx), round(cy - 40))
    else:
        point = (100, 100)
    assert a.getpixel(point) == plain.getpixel(point)


@pytest.mark.parametrize("wall_kind", W.WALLS)
def test_the_preview_uses_drawn_pictures(wall_kind):
    state = _PlaceholderPhotos().want("album", "shuffle", 30, 1.78, wall_kind)
    assert state.frame.wall == wall_kind and len(state.frame.tiles) == W.PLACES[wall_kind]
    assert all(p.id.startswith("placeholder") for p in state.frame.photos)
    assert scene(wall_kind, 640, 360, state.frame).render(T).size == (640, 360)


def test_options():
    for kind in W.WALLS:
        assert photoopts.normalise({"source": "album", "layout": kind})["layout"] == kind


def test_forgotten_photos_leave_no_prints_behind():
    sc = scene("polaroids", 640, 360, wall("polaroids", 4, 640, 360))
    sc.render(T)
    assert sc._prints
    sc.set_photos(PhotoState(None, 0, 0))
    sc.render(T + 1)
    assert not sc._prints


def test_a_key_bar_does_not_turn_a_filled_tile_into_a_whole_photo():
    tiles = [(Image.new("RGB", (960, 610), COLOURS[n]), (n / 2, 0.0, 0.5, 1.0)) for n in range(2)]
    tiles = [(img.resize((960, 900)), box) for img, box in tiles]          # 17 % is cut on the whole screen
    rects = []
    compose_collage(tiles, 1920, 1020, rects, 1080)
    assert rects == [(0, 0, 960, 1020), (960, 0, 960, 1020)]
    tall = [(Image.new("RGB", (730, 1000), COLOURS[0]), (0.0, 0.0, 0.5, 1.0)), tiles[1]]
    compose_collage(tall, 1920, 1000, rects, 1080)                          # over 18 % only because of the bar
    assert rects[0] == (0, 0, 960, 1000)
