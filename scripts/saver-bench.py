#!/usr/bin/env python3
"""Time one frame of every screensaver the display client draws itself (docs/screensavers.md "Drawn in pixels").

Each style runs for ``--frames`` frames of 1/30 s of animation on a framebuffer in an ordinary mapped file, so this
is the drawing cost on this machine without a display. Takes about a minute with the defaults.

    scripts/saver-bench.py [--size 1920x1080] [--bpp 16|32] [--frames 900] [STYLE ...]
"""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import sys
import tempfile
import time
from pathlib import Path

CLIENT = Path(__file__).resolve().parents[1] / "client" / "ttywall-tty"
COLOURS = ["000000", "cc0000", "4e9a06", "c4a000", "3465a4", "75507b", "06989a", "d3d7cf",
           "555753", "ef2929", "8ae234", "fce94f", "729fcf", "ad7fa8", "34e2e2", "eeeeec"]
FORMATS = {16: (11, 5, 5, 6, 0, 5), 32: (16, 8, 8, 8, 0, 8)}


def client():
    loader = importlib.machinery.SourceFileLoader("ttywall_tty", str(CLIENT))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("ttywall_tty", loader))
    sys.modules["ttywall_tty"] = mod
    loader.exec_module(mod)
    return mod


def main() -> None:
    tt = client()
    ap = argparse.ArgumentParser(description="time per frame of the pixel screensavers")
    ap.add_argument("styles", nargs="*", metavar="STYLE", help="default: all")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--bpp", type=int, choices=sorted(FORMATS), default=16)
    ap.add_argument("--frames", type=int, default=2700)
    a = ap.parse_args()
    if unknown := set(a.styles) - set(tt.SAVER_STYLES):
        ap.error(f"unknown style: {', '.join(sorted(unknown))}")
    w, h = (int(v) for v in a.size.lower().split("x"))
    stride = w * a.bpp // 8
    print(f"{w}x{h}, {a.bpp} bpp, {a.frames} frames of 1/30 s")
    print(f"{'style':<11}{'mean ms':>9}{'p99 ms':>9}{'worst ms':>10}{'core at 30 fps':>16}")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fb0"
        path.write_bytes(bytes(stride * h))
        for style in a.styles or tt.SAVER_STYLES:
            fb = tt.Fb(str(path), {"name": "bench", "w": w, "h": h, "stride": stride, "bpp": a.bpp, "rgb": FORMATS[a.bpp]})
            now = [0.0]
            msg = {"style": style, "seed": 7, "speed": "normal", "fps": 30, "t": 1766400000.0, "tz": 0,
                   "clock": "24h", "since": 0, "crit": 0, "other": 0, "colours": COLOURS}
            saver = tt.LocalSaver(tt.SaverCanvas(fb), tt.parse_saver(msg), clock=lambda: now[0])
            saver.frame()      # the first frame builds the picture: not counted
            times = []
            for _ in range(a.frames):
                now[0] += 1 / 30
                t0 = time.perf_counter()
                saver.frame()
                times.append((time.perf_counter() - t0) * 1000)
            fb.close()
            times.sort()
            mean = sum(times) / len(times)
            print(f"{style:<11}{mean:>9.2f}{times[int(len(times) * 0.99)]:>9.2f}{times[-1]:>10.2f}{mean * 3:>15.1f}%", flush=True)


if __name__ == "__main__":
    main()
