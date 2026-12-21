#!/usr/bin/env python3
"""Measure what camera video costs on the true-colour encodings (docs/design/camera-video.md): server time per
picture and bytes per picture for synthetic moving frames at a size and pixel format. Synthetic pictures only.

  PYTHONPATH=src python scripts/measure-video.py [--size 1920x1080] [--frames 40] [--tol 8]
"""
from __future__ import annotations

import argparse
import random
import time

from PIL import Image, ImageDraw, ImageFilter

from ttywall.render.gfx.truecolour import TrueColourEncoder


def frames(w: int, h: int, n: int, motion: str, seed: int = 1):
    rnd = random.Random(seed)
    # a photo-like texture: coarse structure plus sensor noise (the noise is the worst case for zlib)
    coarse = Image.effect_noise((w // 16, h // 16), 60).convert("RGB").resize((w, h), Image.BICUBIC)
    noise = Image.effect_noise((w, h), 10).convert("RGB")
    base = Image.blend(coarse, noise, 0.15).filter(ImageFilter.GaussianBlur(0.6))
    for i in range(n):
        img = base.copy()
        d = ImageDraw.Draw(img)
        if motion == "pan":      # the whole picture shifts: worst case for a differ
            img = Image.new("RGB", (w, h))
            img.paste(base, (-(i * 7) % w, 0))
            img.paste(base, (w - (i * 7) % w, 0))
        else:                    # a few moving objects on a still scene (a person, a car)
            for k in range(3):
                x = (i * (9 + 4 * k) + 300 * k) % (w - 200)
                y = h // 4 + k * h // 5 + int(20 * rnd.random())
                d.rectangle((x, y, x + 180, y + 110), fill=(200 - 40 * k, 90 + 50 * k, 60))
        yield img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--frames", type=int, default=40)
    ap.add_argument("--tol", type=int, default=8)
    ap.add_argument("--level", type=int, default=1)
    a = ap.parse_args()
    w, h = map(int, a.size.split("x"))
    print(f"{w}x{h}, {a.frames} pictures, tolerance {a.tol}, zlib level {a.level}")
    print(f"{'scene':8} {'format':9} {'ms/pic':>7} {'kB/pic':>8} {'max fps/core':>12}  kB/s at 5/10/15/25 fps")
    for motion in ("objects", "pan"):
        for fmt in ("rgb565", "xrgb8888"):
            enc = TrueColourEncoder(fmt, a.tol, a.level)
            imgs = list(frames(w, h, a.frames, motion))
            enc.key(imgs[0])
            t0 = time.perf_counter()
            total = 0
            for im in imgs[1:]:
                total += sum(len(m) for m in enc.delta(im))
            dt = (time.perf_counter() - t0) / (len(imgs) - 1)
            kb = total / (len(imgs) - 1) / 1000
            rates = "/".join(f"{kb * f:,.0f}" for f in (5, 10, 15, 25))
            print(f"{motion:8} {fmt:9} {dt * 1000:7.1f} {kb:8.0f} {1 / dt:12.1f}  {rates}")


if __name__ == "__main__":
    main()
