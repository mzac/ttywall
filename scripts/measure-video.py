#!/usr/bin/env python3
"""Measure what camera video costs (docs/design/camera-video.md). Synthetic pictures only.

Encoder alone: server time and bytes per picture for synthetic moving frames at a size and pixel format:

  PYTHONPATH=src python scripts/measure-video.py [--size 1920x1080] [--frames 40] [--tol 8]

The whole path with several cameras (needs ffmpeg): N ffmpeg processes decode an H.264 test clip made here, at real
time, through the camera hub, the camera scene and the encoder, for --seconds. Prints server CPU (this process),
ffmpeg CPU, pictures a second per camera and bytes a second (no bandwidth cap: what a display would be offered):

  PYTHONPATH=src python scripts/measure-video.py --cameras 4 --source 640x360 --fps 10 [--seconds 10]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import random
import subprocess
import tempfile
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


def clip(path: str, size: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25", "-t", "10",
                    "-vf", "noise=alls=8:allf=t", "-c:v", "libx264", "-preset", "veryfast",
                    "-b:v", "4M" if int(size.split("x")[0]) > 1000 else "800k", "-pix_fmt", "yuv420p", path], check=True)


async def several(n: int, source: str, fps: float, seconds: float, size: tuple[int, int], fmt: str, tol: int) -> None:
    from ttywall.core.cameras import CameraHub
    from ttywall.core.scheduler import FrameSource
    from ttywall.plugins import _ffmpeg
    from ttywall.render.gfx.cameras import CameraScene

    real_argv = _ffmpeg.argv

    def paced(*a, **kw):              # a file is read at real time and for ever, as a camera delivers
        out = real_argv(*a, **kw)
        i = out.index("-i")
        return out[:i] + ["-re", "-stream_loop", "-1"] + out[i:]

    _ffmpeg.argv = paced
    got = [0]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "clip.mp4")
        clip(path, source)

        class Plugin:
            async def frames(self, ctx, camera, *, interval):   # the hub's provider below
                async for pic in _ffmpeg.pictures(path, interval=interval):
                    got[0] += 1
                    yield pic

        hub = CameraHub(lambda sid: FrameSource(Plugin(), None, lambda s: s))
        scene = CameraScene(*size, fmt=fmt, cameras=[("s", f"c{i}", f"Camera {i + 1}") for i in range(n)])
        enc = TrueColourEncoder(fmt, tol, 1)
        enc.key(scene.render(time.time()))
        states = lambda: [hub.want("s", f"c{i}", 1.0 / fps) for i in range(n)]
        scene.feed(states())
        deadline = time.monotonic() + 25
        while any(s.frame is None for s in states()):      # ffmpeg's start is not measured
            if time.monotonic() > deadline:
                raise SystemExit(f"no picture: {[s.error for s in states()]}")
            await asyncio.sleep(0.05)
        t0, c0, k0, total, last, got[0] = time.monotonic(), os.times(), time.process_time(), 0, None, 0

        def tick() -> int:
            nonlocal last
            img = scene.render(time.time())
            if img is last:
                return 0
            last = img
            return sum(len(m) for m in enc.delta(img))

        while (now := time.monotonic()) - t0 < seconds:
            scene.feed(states())
            total += await asyncio.to_thread(tick)
            await asyncio.sleep(max(0.0, 1.0 / fps - (time.monotonic() - now)))
        el, cpu, arrived = time.monotonic() - t0, time.process_time() - k0, got[0]
        await hub.close()             # ffmpeg is reaped: its CPU time is now in os.times().children_*
        c1 = os.times()
        run = time.monotonic() - t0
        ff = c1.children_user + c1.children_system - c0.children_user - c0.children_system
    print(f"{n} x {source} at {fps:g}/s -> {size[0]}x{size[1]} {fmt}: {arrived / n / el:.1f} pictures/s per camera, "
          f"server {cpu / el:.2f} cores, ffmpeg {ff / run:.2f} cores (start included), {total / el / 1000:,.0f} kB/s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--frames", type=int, default=40)
    ap.add_argument("--tol", type=int, default=8)
    ap.add_argument("--level", type=int, default=1)
    ap.add_argument("--cameras", type=int, default=0, help="measure the whole path with this many cameras")
    ap.add_argument("--source", default="1920x1080", help="size of each camera's stream (with --cameras)")
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--format", default="rgb565", choices=("rgb565", "xrgb8888"))
    a = ap.parse_args()
    w, h = map(int, a.size.split("x"))
    if a.cameras:
        asyncio.run(several(a.cameras, a.source, a.fps, a.seconds, (w, h), a.format, a.tol))
        return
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
