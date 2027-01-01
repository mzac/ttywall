"""Graphics scene, differ and encoder (D26): unit tests on geometry, bytes and determinism, not on glyph pixels."""
from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx import available, encoder, make_scene  # noqa: E402
from ttywall.render.gfx.differ import TILE, dirty_rects  # noqa: E402
from ttywall.render.gfx.palette import CYAN, RAMP, RED, PixelFormat, canon_lut, palette  # noqa: E402
from ttywall.render.gfx.radar import RadarScene, plan_layout  # noqa: E402

T = 1_800_000_000.0
SMALL = (480, 270)


def scene(w=SMALL[0], h=SMALL[1], n=12, **kw) -> RadarScene:
    kw.setdefault("scope", "round")           # the geometry tests below are those of the round scope (square: test_square.py)
    sc = RadarScene(w, h, **kw)
    sc.update(facts(n), T)
    return sc


# ---- differ -------------------------------------------------------------------------------------------------------


def blank(w=100, h=70):
    return Image.new("L", (w, h), 0)


def test_dirty_none_and_all():
    a = blank()
    assert dirty_rects(a, a.copy()) == []
    assert dirty_rects(None, a) == [(0, 0, 100, 70)]
    assert dirty_rects(blank(50, 50), a) == [(0, 0, 100, 70)]


def test_dirty_rects_cover_every_change_and_clip():
    a, b = blank(), blank()
    pts = [(0, 0), (99, 69), (50, 33), (51, 34), (17, 60)]
    for p in pts:
        b.putpixel(p, 9)
    rects = dirty_rects(a, b)
    for x, y in pts:
        assert any(rx <= x < rx + rw and ry <= y < ry + rh for rx, ry, rw, rh in rects)
    for rx, ry, rw, rh in rects:
        assert rw > 0 and rh > 0 and rx + rw <= 100 and ry + rh <= 70
        assert rx % TILE == 0 and ry % TILE == 0
    area = sum(w * h for _, _, w, h in rects)
    assert area < 100 * 70


def test_dirty_rects_do_not_overlap():
    a, b = blank(200, 100), blank(200, 100)
    for p in [(5, 5), (150, 5), (5, 90), (100, 50), (101, 20)]:
        b.putpixel(p, 3)
    cells = set()
    for x, y, w, h in dirty_rects(a, b):
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                assert (xx, yy) not in cells
                cells.add((xx, yy))


# ---- encoder round trip, with a pure-Python decoder like the client's ------------------------------------------------


def decode_messages(msgs: list[bytes], fb: bytearray, w: int, h: int) -> tuple[int, bool]:
    """What the display client does with P messages: validate, inflate with the size bound, copy rows."""
    seq = None
    key = False
    for i, m in enumerate(msgs):
        s, flags, enc, nrect = encoder.P_HDR.unpack_from(m)
        assert enc == encoder.ENC_IDX8Z and len(m) <= encoder.MAX_MESSAGE
        assert seq in (None, s)
        seq = s
        key = bool(flags & encoder.F_KEY)
        assert bool(flags & encoder.F_END) == (i == len(msgs) - 1)
        off = encoder.P_HDR.size
        rects = [encoder.RECT.unpack_from(m, off + 8 * k) for k in range(nrect)]
        off += 8 * nrect
        total = 0
        for x, y, rw, rh in rects:
            assert rw > 0 and rh > 0 and x + rw <= w and y + rh <= h
            total += rw * rh
        assert total <= 2 * w * h
        d = zlib.decompressobj()
        raw = d.decompress(m[off:], total)
        assert len(raw) == total and not d.unused_data and d.eof
        p = 0
        for x, y, rw, rh in rects:
            for r in range(rh):
                fb[(y + r) * w + x:(y + r) * w + x + rw] = raw[p:p + rw]
                p += rw
    return seq, key


def test_roundtrip_key_then_deltas():
    sc = scene()
    w, h = sc.size
    enc = encoder.PictureEncoder()
    fb = bytearray(w * h)
    n_delta = 0
    for i in range(6):
        img = sc.render(T + 0.4 * i)
        msgs = enc.key(img) if i == 0 else enc.delta(img)
        if i == 0:
            assert decode_messages(msgs, fb, w, h)[1] is True
        elif msgs:
            n_delta += 1
            assert decode_messages(msgs, fb, w, h)[1] is False
        assert bytes(fb) == img.tobytes()
    assert n_delta >= 3
    assert enc.delta(img) == []                    # nothing changed: nothing sent, no seq used
    s = enc.seq
    assert enc.delta(img) == [] and enc.seq == s


def test_large_picture_splits_over_messages():
    w, h = 1500, 1000                              # 1.5 MB of random-ish pixels: more than one message
    import random
    rng = random.Random(1)
    img = Image.frombytes("L", (w, h), rng.randbytes(w * h))
    msgs = encoder.encode(5, img, [(0, 0, w, h)], True)
    assert len(msgs) >= 2 and all(len(m) <= encoder.MAX_MESSAGE for m in msgs)
    fb = bytearray(w * h)
    assert decode_messages(msgs, fb, w, h) == (5, True)
    assert bytes(fb) == img.tobytes()


def test_g_frames():
    import base64
    import json
    on = json.loads(encoder.g_on(480, 270, 2, palette()))
    assert on["on"] is True and on["scale"] == 2 and len(base64.b64decode(on["pal"])) == 768
    assert json.loads(encoder.g_off()) == {"on": False}
    with pytest.raises(ValueError):
        encoder.g_on(1, 1, 1, b"x")


# ---- palette / pixel formats ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["p7", "green", "amber"])
def test_palette(kind):
    p = palette(kind)
    assert len(p) == 768
    assert p[:3] == b"\0\0\0"
    # the ramp never gets darker as the index rises
    lum = [sum(p[3 * i:3 * i + 3]) for i in range(RAMP)]
    assert all(b >= a - 3 for a, b in zip(lum, lum[1:]))


def test_canon_folds_on_rgb565_only():
    p = palette("p7")
    c = canon_lut(p, "rgb565")
    assert len(set(c[:RAMP])) < RAMP * 0.6
    assert all(c[c[i]] == c[i] for i in range(256))
    assert canon_lut(p, "xrgb8888") is None
    assert canon_lut(p, None) is None
    assert PixelFormat.parse("16:11/5,5/6,0/5") == PixelFormat.parse("rgb565")
    with pytest.raises(ValueError):
        PixelFormat.parse("nonsense")


def test_scene_uses_folded_indices_only():
    sc = scene(fmt="rgb565")
    used = set(sc.render(T + 1).tobytes())
    c = canon_lut(sc.palette(), "rgb565")
    assert all(c[v] == v for v in used)


# ---- determinism and the scene ---------------------------------------------------------------------------------------


def test_deterministic_at_fixed_t():
    a = scene(labels=False)
    b = scene(labels=False)
    for t in (T + 0.3, T + 1.9, T + 4.0):
        b.render(t)                                # b renders other frames first
    assert a.render(T + 7.3).tobytes() == b.render(T + 7.3).tobytes()
    assert a.render(T + 7.3).tobytes() == a.render(T + 7.3).tobytes()


def test_deterministic_with_labels_fresh_scenes():
    a, b = scene(), scene()
    assert a.render(T + 5.5).tobytes() == b.render(T + 5.5).tobytes()


def test_beam_moves_and_blips_jump_once_per_sweep():
    sc = scene(n=3, labels=False)
    assert sc.render(T + 1).tobytes() != sc.render(T + 2).tobytes()
    tr = sc.tracks[0]
    m0, h = sc._hits(tr, T + 3, sc.period)
    m1, h1 = sc._hits(tr, T + 3 + sc.period, sc.period)
    assert m1 == m0 + 1
    assert h1[1][0] == pytest.approx(h[0][0])      # last sweep's newest hit is this sweep's second


def test_no_coordinates_anywhere():
    root = Path(__file__).resolve().parents[3] / "src/ttywall/render/gfx"
    for f in root.glob("*.py"):
        if f.name in ("geo.py", "map.py", "osmmap.py"):      # #153: the map modules take the receiver position as input, nothing else here
            continue
        if f.name in ("weather.py", "weatherdata.py", "wxdash.py"):   # #599: the weather scene's optional page options for the
            continue                                                   # sunrise (like the suntimes widget), never a source's place
        if f.name in ("worldmap.py", "satellites.py"):   # #744: the world map and the satellites' own sub-points; the page's
            continue                                     # model has no observer at all (test_satellites_scene)
        if f.name == "launches.py":   # #820: the public launch pads of the feed; the source has no location option
            continue
        if f.name == "quakes.py":   # #540: the public epicentres; the facts it draws never depend on the location
            continue                # (test_hazards.test_map_points_do_not_depend_on_the_location)
        if f.name == "picture.py":  # #815: the point below a weather satellite and the Sun's, never a user's place
            continue
        assert not re.search(r"\b(lat|lon|lng|latitude|longitude)\b", f.read_text(), re.I), f
    sc = scene()
    assert not [a for a in vars(sc) if re.search(r"lat|lon", a)]
    assert "latitude" not in str(facts(3))


def test_emergency_is_red_and_cyan_on_amber():
    for kind, accent in (("p7", RED), ("amber", CYAN)):
        sc = scene(480 * 2, 270 * 2, n=12, kind=kind, fmt=None)
        img = sc.render(T + 1)
        used = {v for v in img.tobytes() if accent <= v < accent + 4}
        assert used, kind
        # and the crit border (no alert set): none of the accent colours of the other emergency colour
    sc = scene(960, 540, n=12, kind="p7", fmt=None)
    assert not {v for v in sc.render(T + 1).tobytes() if CYAN <= v < CYAN + 4}


AMBER_TOP = 243


def test_alert_border_and_counts():
    sc = scene(960, 540, fmt=None)
    base = sc.render(T + 1)
    sc.set_alert(2, 1, True)
    a, b = sc.render(T + 1), sc.render(T + 2)
    assert a.getpixel((0, 0)) in range(RED, RED + 4) and a.getpixel((0, 0)) != b.getpixel((0, 0))  # two phases
    assert base.getpixel((0, 0)) == 0
    rects = dirty_rects(base, a)
    assert rects
    sc.set_alert(0, 1)
    assert sc.render(T + 1).getpixel((0, 0)) in range(240, 244)   # warn: amber
    sc.set_alert(0, 1, flash=False)                                 # the flash policy says steady
    assert sc.render(T + 1).getpixel((0, 0)) == sc.render(T + 2).getpixel((0, 0)) == AMBER_TOP
    sc.set_alert(0, 0, unknown=1)
    assert sc.render(T + 1).getpixel((0, 0)) == 0                   # unknown: counted, no border


def test_no_data_marking():
    sc = scene(960, 540, fmt=None)
    live = sc.render(T + 1)
    sc.set_no_data(T + 0.5)
    img = sc.render(T + 1)
    assert not sc.labels and not sc._shown                           # no blips, no data blocks
    assert sum(img.tobytes()) < sum(live.tobytes())
    sc.set_no_data(None)
    sc.update(facts(12), T + 2)
    sc.render(T + 3)
    assert sc.tracks and sc._shown


def test_stale_tracks_coast_then_drop():
    sc = scene(n=4, labels=False)
    sc.render(T + 1)
    assert len(sc._shown) == 4 and not any(tr.coasting(T + 1) for tr, _ in sc._shown)
    sc.render(T + 20)
    assert all(tr.coasting(T + 20) for tr, _ in sc._shown)           # no fresh position: dimmer, no flash
    sc.render(T + 3 * sc.period + 1)
    assert sc._shown == []


def test_crowded_scope_drops_line_two_and_blocks_never_overlap():
    sc = RadarScene(1280, 720, fmt=None, scope="round")
    sc.update(facts(80, seed=3, range_nm=60), T)
    sc.render(T + 2)
    assert sc.labels
    lines = [n for _, n, _ in sc.labels]
    assert 1 in lines and 2 in lines
    assert len(sc.labels) < 80                                       # a block that fits nowhere is dropped, not shrunk
    for i, (_, _, a) in enumerate(sc.labels):
        for _, _, b in sc.labels[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def test_max_labels():
    sc = RadarScene(*SMALL, fmt=None, max_labels=3, scope="round")
    sc.update(facts(20), T)
    sc.render(T + 1)
    assert len(sc.labels) <= 3


@pytest.mark.parametrize("w,h,panel,show_list", [(1920, 1080, "right", True), (1280, 700, "right", False),
                                                 (1024, 768, "none", False), (1080, 1920, "below", True),
                                                 (800, 1280, "below", True)])
def test_layouts(w, h, panel, show_list):
    lay = plan_layout(w, h, scope="round")
    assert (lay.panel, lay.show_list) == (panel, show_list)
    sc = RadarScene(w // 2, h // 2, fmt=None, scope="round") if w > 1200 else RadarScene(w, h, fmt=None, scope="round")
    sc.update(facts(10), T)
    img = sc.render(T + 1)
    assert img.size == sc.size and img.mode == "L"


def test_layout_none_still_shows_header_counts():
    sc = RadarScene(1024, 768, fmt=None, scope="round")
    sc.update(facts(5), T)
    quiet = sc.render(T + 1)
    sc.set_alert(1, 0)
    loud = sc.render(T + 1)
    m = sc.m
    box = loud.crop((m, m, m + 300, m + 40))
    assert any(RED <= v < RED + 4 for v in box.tobytes())
    assert not any(RED <= v < RED + 4 for v in quiet.crop((m, m, m + 300, m + 40)).tobytes())


def test_range_change_redraws_rings():
    sc = scene(fmt=None)
    a = sc.render(T + 1).tobytes()
    sc.range_opt = 50.0
    assert sc.render(T + 1).tobytes() != a


def test_make_scene_and_availability():
    assert available()
    assert isinstance(make_scene("radar", *SMALL), RadarScene)
    with pytest.raises(ValueError):
        make_scene("nope", *SMALL)


def test_untrusted_text_is_printable_only():
    f = facts(3)
    f["names"] = "4ca000 AB\x1b[31mC\x07D1 A320 -\n4ca001 - - -\n4ca002 \u202eEVIL B738 -"
    sc = RadarScene(*SMALL, fmt=None, scope="round")
    sc.update(f, T)
    sc.render(T + 1)                                                 # must not raise


def test_font_bundle_has_licence():
    d = Path(__file__).resolve().parents[3] / "src/ttywall/render/fonts"
    assert (d / "DejaVuSansMono.ttf").stat().st_size > 100_000
    assert (d / "DejaVuSansMono-Bold.ttf").stat().st_size > 100_000
    lic = (d / "LICENSE-DejaVu.txt").read_text()
    assert "Bitstream" in lic and "PROVIDED \"AS IS\"" in lic


def test_split_bounds_the_rectangle_table():
    """Many small rectangles: no message may carry more than MAX_RECTS (the 1 MiB limit holds with the table)."""
    from ttywall.render.gfx.encoder import MAX_MESSAGE, MAX_RAW, MAX_RECTS, split_rects

    rects = [(x * 2, y, 1, 1) for y in range(200) for x in range(100)]
    groups = split_rects(rects)
    assert sum(len(g) for g in groups) == len(rects) and max(len(g) for g in groups) <= MAX_RECTS
    assert MAX_RAW * 1.001 + 64 + 8 * MAX_RECTS + 8 < MAX_MESSAGE


def test_track_history_is_drawn_behind_each_aircraft():
    """The source's trail points (east/north km, oldest first) draw a fading line up to the aircraft."""
    base = facts(1, emergency=None)
    tracks = base["tracks"]
    with_trail = dict(base)
    sc0 = RadarScene(*SMALL)
    sc0.update(base, T)
    e, n = sc0.tracks[0].ac.e, sc0.tracks[0].ac.n
    # a straight history 4 steps back towards the receiver
    with_trail["trails"] = [v for k in (4, 3, 2, 1) for v in (0, round(e * (1 - 0.06 * k), 2), round(n * (1 - 0.06 * k), 2))]
    assert with_trail["tracks"] is tracks
    sc1 = RadarScene(*SMALL)
    sc1.update(with_trail, T)
    assert len(sc1.tracks[0].trail) == 4
    a, b = sc0.render(T), sc1.render(T)
    px, py = sc1._px(e * (1 - 0.06 * 3), n * (1 - 0.06 * 3))   # on the history line, away from the plane
    px += sc1.ox                                              # the scope is pasted at x = ox in the picture
    box = (int(px) - 3, int(py) - 3, int(px) + 4, int(py) + 4)
    assert max(b.crop(box).getdata()) > max(a.crop(box).getdata())


def test_radar_decay_image_matches_the_reference_lut() -> None:
    from ttywall.render.gfx.radar import RadarScene
    sc = RadarScene(320, 240)
    for a16 in (0, 1, 777, 32768, 65535):
        lut = list(bytes(reversed(sc.D[:a16 + 1])) + bytes(reversed(sc.D[a16 + 1:])))
        assert sc._decay_image(a16).tobytes() == sc.theta.point(lut, "L").tobytes()


def test_radar_hits_cache_agrees_with_a_fresh_solve() -> None:
    from ttywall.render.gfx.radar import NHITS
    sc = scene(n=6)
    P = sc.period
    for tr in sc.tracks:
        for i in range(60):
            t = T + i * 0.7
            m0, hits = sc._hits(tr, t, P)
            fresh = type(tr)(tr.ac, tr.t_fix, tr.key)
            m0f, hf = sc._hits(fresh, t, P)
            assert m0 == m0f and len(hits) == NHITS
            for a, b in zip(hits, hf):
                assert all(abs(x - y) < 1e-3 for x, y in zip(a, b))
        assert len(tr.hit_cache[1]) <= NHITS + 1
        tr2 = type(tr)(tr.ac, tr.t_fix, tr.key)
        assert tr2.hit_cache is None                      # a new fix starts empty
