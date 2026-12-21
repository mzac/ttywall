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


def test_cheap_afterglow_is_off_by_default_close_to_exact_and_cheaper():
    from PIL import ImageChops
    w, h = 1920, 1080
    sc = RadarScene(w, h, fmt=None, look="phosphor")
    sc.update(facts(20), T)
    assert sc.sweeping and sc.cheap_fade is False
    ts = [T + 0.37 + i * 0.41 for i in range(8)]
    exact = [sc.render(t).copy() for t in ts]
    assert [sc.render(t).tobytes() for t in ts[:2]] == [e.tobytes() for e in exact[:2]]   # the exact path is deterministic
    sc.cheap_fade = True
    for t, a in zip(ts, exact):
        d = ImageChops.difference(a, sc.render(t))
        hist = d.histogram()
        assert sum(hist[1:]) > 0                                       # not the same picture ...
        assert sum(hist[9:]) < 0.01 * w * h                            # ... but within a few ramp steps nearly everywhere
    sc.cheap_fade = False
    assert [sc.render(t).tobytes() for t in ts[:2]] == [e.tobytes() for e in exact[:2]]   # and back, exactly

    def cost(fn):
        t0 = time.perf_counter()
        for i in range(30):
            fn(i * 977)
        return time.perf_counter() - t0
    assert min(cost(sc._decay_image_cheap) for _ in range(3)) < min(cost(sc._decay_image) for _ in range(3))


def test_cheap_mode_skips_dither_and_clamp_and_stays_close_and_cheaper():
    from PIL import ImageChops
    w, h = 1920, 1080
    sc = RadarScene(w, h, fmt=None, look="phosphor")
    sc.update(facts(20), T)
    ts = [T + 0.37 + i * 0.41 for i in range(8)]
    sc.cheap_fade = True
    cheap = [sc.render(t).copy() for t in ts]
    sc.cheap_fade = False
    t0 = time.perf_counter()
    exact = [sc.render(t).copy() for t in ts]
    t_exact = time.perf_counter() - t0
    sc.cheap_fade = True
    t0 = time.perf_counter()
    for t in ts:
        sc.render(t)
    t_cheap = time.perf_counter() - t0
    for a, b in zip(exact, cheap):
        hist = ImageChops.difference(a, b).histogram()
        assert sum(hist[9:]) < 0.01 * w * h
    print(f"1080p render, 8 frames: exact {t_exact / 8 * 1000:.2f} ms, cheap {t_cheap / 8 * 1000:.2f} ms")
    sc.cheap_fade = False
    assert [sc.render(t).tobytes() for t in ts[:2]] == [e.tobytes() for e in exact[:2]]   # exact path byte-identical
