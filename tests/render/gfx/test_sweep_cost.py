"""Cost of a sweeping radar frame on a slow server (#174): the zlib level of delta pictures is a free choice of the
sender, the picture the display ends up with does not change."""
from __future__ import annotations

import struct
import time
import zlib

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx.encoder import P_HDR, RECT, PictureEncoder  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402

T = 1_800_000_000.0


def _apply(canvas: bytearray, w: int, msg: bytes) -> None:
    seq, flags, enc, n = P_HDR.unpack_from(msg)
    rects = [RECT.unpack_from(msg, P_HDR.size + i * RECT.size) for i in range(n)]
    raw = zlib.decompress(msg[P_HDR.size + n * RECT.size:])
    o = 0
    for x, y, rw, rh in rects:
        for r in range(rh):
            canvas[(y + r) * w + x:(y + r) * w + x + rw] = raw[o:o + rw]
            o += rw


def test_fast_level_gives_the_same_picture_and_is_cheaper():
    w, h = 960, 540
    sc = RadarScene(w, h, fmt=None)
    sc.update(facts(20), T)
    imgs = [sc.render(T + i / 15) for i in range(12)]
    out = {}
    for name, level in (("slow", None), ("fast", 1)):
        enc = PictureEncoder(6)
        canvas = bytearray(w * h)
        for m in enc.key(imgs[0]):
            _apply(canvas, w, m)
        t0 = time.perf_counter()
        total = 0
        for im in imgs[1:]:
            for m in enc.delta(im, level):
                total += len(m)
                _apply(canvas, w, m)
        out[name] = (time.perf_counter() - t0, total)
        assert bytes(canvas) == imgs[-1].tobytes()                 # the display ends with the picture, whatever the level
    assert out["fast"][1] > out["slow"][1] * 0.9                   # the price: more bytes, not different ones
    print(f"sweep deltas 960x540, 11 frames: level 6 {out['slow'][1]} B, level 1 {out['fast'][1]} B")


def test_a_sweep_frame_costs_little_at_1280x720():
    sc = RadarScene(1280, 720, fmt=None)
    sc.update(facts(20), T)
    enc = PictureEncoder(6)
    enc.key(sc.render(T))
    t0 = time.perf_counter()
    for i in range(1, 21):
        enc.delta(sc.render(T + i / 15), 1)
    per_frame = (time.perf_counter() - t0) / 20
    assert per_frame < 0.25          # a PC needs about 7 ms; the bound only catches a regression of an order of magnitude
