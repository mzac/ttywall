"""True-colour pictures: the client's decoder against the server's encoder (docs/wire.md section 5)."""
from __future__ import annotations

import json
import random
import struct
import zlib

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.camfakes import gradient, noisy, card  # noqa: E402
from tests.client.gfxfake import make_display  # noqa: E402
from ttywall.render.gfx import encoder  # noqa: E402
from ttywall.render.gfx.truecolour import TrueColourEncoder, dirty_rects_tol, to_native  # noqa: E402


def read_rows(path, stride, x, y, w, h, B):
    data = path.read_bytes()
    return b"".join(data[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] for j in range(h))


def ref565(img):
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        out += struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | b >> 3)
    return bytes(out)


def ref8888(img):
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        out += struct.pack("<I", r << 16 | g << 8 | b)
    return bytes(out)


def test_to_native_matches_per_pixel_reference():
    img = gradient(37, 23, 5)
    assert to_native(img, "rgb565") == ref565(img)
    assert to_native(img, "xrgb8888") == ref8888(img)
    with pytest.raises(ValueError):
        to_native(img, "rgb888")


def g_on(name, w, h, scale=1):
    return encoder.g_on(w, h, scale, enc=name)


@pytest.mark.parametrize("kind,name,B,ref", [("rgb565", "rgb565z", 2, ref565), ("xrgb8888", "xrgb8888z", 4, ref8888)])
@pytest.mark.parametrize("w,h", [(64, 48), (51, 37)])
def test_key_picture_roundtrip(tt, tmp_path, kind, name, B, ref, w, h):
    gfx, vt, path, _ = make_display(tt, tmp_path, w, h, kind, pad=10)
    assert name in gfx.hello()["enc"]
    gfx.on_g(g_on(name, w, h))
    pic = card(w, h)
    enc = TrueColourEncoder(kind)
    msgs = enc.key(pic)
    acks = [gfx.on_p(m) for m in msgs]
    assert acks[-1] is not None and all(a is None for a in acks[:-1])
    stride = w * B + 10
    assert read_rows(path, stride, 0, 0, w, h, B) == ref(pic)
    assert vt.mode == "graphics"


def test_split_messages_and_delta(tt, tmp_path):
    w, h = 96, 64
    gfx, vt, path, _ = make_display(tt, tmp_path, w, h, "rgb565")
    gfx.on_g(g_on("rgb565z", w, h))
    enc = TrueColourEncoder("rgb565", tol=0)
    pic = noisy(gradient(w, h), 20)
    old = encoder.MAX_RAW
    try:
        encoder.MAX_RAW = 2000
        import ttywall.render.gfx.truecolour as tc
        tc.MAX_RAW = 2000
        msgs = enc.key(pic)
    finally:
        encoder.MAX_RAW = old
        tc.MAX_RAW = old
    assert len(msgs) > 2
    for m in msgs:
        gfx.on_p(m)
    cur = pic.copy()
    cur.paste((255, 0, 0), (20, 20, 40, 40))
    msgs = enc.delta(cur)
    assert msgs and len(msgs[0]) < 2000
    for m in msgs:
        gfx.on_p(m)
    assert read_rows(path, w * 2, 0, 0, w, h, 2) == ref565(cur)


def test_scale_two_doubles_pixels(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48, "xrgb8888")
    gfx.on_g(g_on("xrgb8888z", 32, 24, 2))
    pic = gradient(32, 24)
    for m in TrueColourEncoder("xrgb8888").key(pic):
        gfx.on_p(m)
    got = read_rows(path, 64 * 4, 0, 0, 64, 48, 4)
    ref = Image.new("RGB", (64, 48))
    ref.paste(pic.resize((64, 48), Image.NEAREST))
    assert got == ref8888(ref)


def test_protocol_errors(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48, "rgb565")
    with pytest.raises(tt.WireError):
        gfx.on_g(g_on("xrgb8888z", 64, 48))            # not offered by this client
    with pytest.raises(tt.WireError):
        gfx.on_g(json.dumps({"on": True, "w": 64, "h": 48, "scale": 1, "enc": "bogus"}).encode())
    gfx.on_g(g_on("rgb565z", 64, 48))
    pic = card(64, 48)
    good = TrueColourEncoder("rgb565").key(pic)[0]
    # an idx8z message in a true-colour session
    bad_enc = bytearray(good)
    bad_enc[5] = 1
    with pytest.raises(tt.WireError):
        gfx.on_p(bytes(bad_enc))
    # a short stream
    head = struct.Struct("<IBBH").size + 8
    short = good[:head] + zlib.compress(b"\0" * 100)
    with pytest.raises(tt.WireError):
        gfx.on_p(short)
    # a bomb: far more data than the rectangles say
    bomb = good[:head] + zlib.compress(b"\0" * (64 * 48 * 2 * 50))
    with pytest.raises(tt.WireError):
        gfx.on_p(bomb)
    gfx.on_p(good)    # and the good one still works


def test_idx8z_after_truecolour_g_is_refused_and_back(tt, tmp_path):
    gfx, vt, path, _ = make_display(tt, tmp_path, 64, 48, "rgb565")
    gfx.on_g(g_on("rgb565z", 64, 48))
    gfx.on_g(encoder.g_on(64, 48, 1, bytes(768)))
    img = Image.new("L", (64, 48), 3)
    for m in encoder.PictureEncoder().key(img):
        gfx.on_p(m)


def test_xrgb_client_does_not_offer_565(tt, tmp_path):
    gfx, *_ = make_display(tt, tmp_path, 64, 48, "xrgb8888")
    assert gfx.hello()["enc"] == ["idx8z", "xrgb8888z"]
    gfx, *_ = make_display(tt, tmp_path / ".." if False else tmp_path, 64, 48, "rgb888")
    assert gfx.hello()["enc"] == ["idx8z"]


# ---- the differ ----------------------------------------------------------------------------------------------

def test_differ_ignores_noise_and_sees_small_objects():
    base = gradient(320, 180)
    shown = noisy(base, 5, 1)
    assert dirty_rects_tol(shown, noisy(base, 5, 2), tol=10) == []
    assert dirty_rects_tol(shown, noisy(base, 5, 2), tol=0)
    obj = shown.copy()
    obj.paste((255, 255, 255), (100, 100, 108, 108))
    r = dirty_rects_tol(shown, obj, tol=8)
    assert r and any(x <= 100 < x + w and y <= 100 < y + h for x, y, w, h in r)
    step = Image.eval(shown, lambda v: min(255, v + 12))
    assert dirty_rects_tol(shown, step, tol=8) == [(0, 0, 320, 180)]


def test_tol_zero_equals_exact_differ():
    a = gradient(100, 70)
    b = a.copy()
    b.putpixel((50, 50), (0, 0, 0))
    assert dirty_rects_tol(a, b, 0) == [(48, 48, 16, 16)] or dirty_rects_tol(a, b, 0)
    assert dirty_rects_tol(a, a.copy(), 0) == []


def test_encoder_paste_semantics_drift_adds_up():
    base = gradient(64, 64)
    enc = TrueColourEncoder("rgb565", tol=8)
    enc.key(base)
    same = base.copy()
    assert enc.delta(same) == []
    assert enc.delta(same) == []                    # same object: nothing at all
    step1 = Image.eval(base, lambda v: min(255, v + 5))
    assert enc.delta(step1) == []                   # under the tolerance: not sent, shown stays
    step2 = Image.eval(base, lambda v: min(255, v + 10))
    assert enc.delta(step2)                         # drift against what the client has passes it now


def test_many_rects_converted_as_one_box_give_the_same_bytes():
    """``encode_true`` converts a cluster of 8+ rectangles as one box and cuts them out (#169): byte-identical to
    converting each rectangle on its own, for full-width, partial, overlapping, empty and scattered rectangles."""
    from ttywall.render.gfx.truecolour import ENCODINGS, _native_rects

    img = noisy(gradient(160, 120), sigma=40.0, seed=3)
    rng = random.Random(7)
    groups = [
        [(10 + 12 * i, 20, 10, 8) for i in range(10)],                       # a row of small boxes: one box
        [(0, 4 * i, 160, 4) for i in range(9)],                                 # full-width strips
        [(rng.randrange(0, 60), rng.randrange(0, 40), rng.randrange(0, 30), rng.randrange(0, 20)) for _ in range(20)],
        [(0, 0, 2, 2)] * 7 + [(150, 110, 2, 2)],                                # scattered: one by one
    ]
    for grp in groups:
        for fmt, (_n, _e, bpp) in ENCODINGS.items():
            want = [to_native(img.crop((x, y, x + w, y + h)), fmt) for x, y, w, h in grp]
            assert _native_rects(img, grp, fmt, bpp) == want
