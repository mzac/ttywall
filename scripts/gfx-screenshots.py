#!/usr/bin/env python3
"""The README pictures of the graphics pages, rendered by the same scenes a display in graphics mode shows.

Synthetic data only: the radar shows made-up traffic (tests/render/gfx/synth.py) around a public airport on the
bundled vector map; the camera page shows four CC0 photos from Wikimedia Commons (docs/images/src, credits in
docs/images/CREDITS.md), never a real camera; the studio clock shows a fixed moment.

    PYTHONPATH=src .venv/bin/python scripts/gfx-screenshots.py [--out docs/images]
"""
from __future__ import annotations

import argparse
import math
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "render" / "gfx"))

from PIL import Image, ImageDraw, ImageEnhance  # noqa: E402

import synth  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.render.gfx.cameras import CameraScene  # noqa: E402
from ttywall.render.gfx.radar import RadarScene  # noqa: E402
from ttywall.render.gfx.scene import font  # noqa: E402

T = 1767268800.0 + 14 * 3600 + 23 * 60      # a fixed moment, so the pictures only change when the code does
AIRPORT = (52.31, 4.76)                      # Amsterdam Schiphol: a public place, not anyone's receiver
PHOTOS = [("camera-driveway.jpg", "Driveway"), ("camera-front-yard.jpg", "Front yard"),
          ("camera-street.jpg", "Street"), ("camera-cul-de-sac.jpg", "Cul-de-sac")]


def radar(out: Path) -> None:
    """radar.png: the default look (atc, square scope); radar-tracker.png and radar-phosphor.png: the other looks."""
    f = synth.facts(n=34, seed=11, range_nm=90, emergency=None)
    stride = len(f["tracks"]) // f["count"]
    trails = []
    for i in range(f["count"]):           # a short history behind each aircraft, along its track
        e, n, _alt, gs, trk = f["tracks"][i * stride:i * stride + 5]
        rad, step = math.radians(trk), max(1.5, gs / 120)
        for k in range(11, 0, -1):      # oldest first, as the source's trails are
            trails += [i, round(e - math.sin(rad) * step * k, 2), round(n - math.cos(rad) * step * k, 2)]
    f["trails"] = trails
    for look, name in (("atc", "radar.png"), ("tracker", "radar-tracker.png"), ("phosphor", "radar-phosphor.png")):
        sc = RadarScene(1920, 1080, range_km=170, map="vector", look=look)
        sc.set_home(AIRPORT)
        sc.update(f, T)
        sc.set_alert(0, 0, False)
        sc.render(T + 0.4)
        im = sc.render(T + 2.6)
        if im.mode in ("L", "P"):             # the display applies the palette; here it is applied to the file
            im = im.convert("L").convert("P")
            im.putpalette(sc.palette())
        im.convert("RGB").save(out / name, optimize=True)


def cameras(out: Path) -> None:
    rng = random.Random(5)
    states, cams = [], []
    for i, (fn, label) in enumerate(PHOTOS):
        im = ImageEnhance.Color(Image.open(ROOT / "docs" / "images" / "src" / fn).convert("RGB")).enhance(0.85)
        px = im.load()
        for _ in range(40000):            # a little sensor noise
            x, y = rng.randrange(im.width), rng.randrange(im.height)
            r, g, b = px[x, y]
            k = rng.randint(-10, 10)
            px[x, y] = (max(0, min(255, r + k)), max(0, min(255, g + k)), max(0, min(255, b + k)))
        d, f = ImageDraw.Draw(im), font(22, True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(T - 1))
        d.text((24, 20), stamp, font=f, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
        d.text((im.width - 24, 20), f"CAM {i + 1}", font=f, fill=(255, 255, 255), stroke_width=2,
               stroke_fill=(0, 0, 0), anchor="ra")
        states.append(CameraState(frame=CameraFrame(image=im, t=T - 1, size=im.size, seq=i + 1)))
        cams.append(("cams", str(i), label))
    cs = CameraScene(1920, 1080, cameras=cams, layout="2x2", title="CAMERAS", tz="UTC", fit="fill")
    cs.set_alert(0, 0, False)
    cs.feed(states)
    cs.render(T).convert("RGB").save(out / "cameras.jpg", quality=85, optimize=True)


def studio(out: Path) -> None:
    from ttywall.core import clockopts as CO
    from ttywall.render import gfx
    o = CO.normalise({"colour": "blue", "seconds_ring": "red", "seconds_digits": "red", "hour_format": "12h",
                      "tz": "Europe/Amsterdam",
                      "zones": [{"label": "NYC", "tz": "America/New_York"}, {"label": "TOK", "tz": "Asia/Tokyo"}],
                      "lamps": [{"label": "NTP LOCK", "source": "ntp", "fact": "lock", "on": "locked", "colour": "green"},
                                {"label": "ON AIR", "source": "ha", "fact": "on_air", "on": "on", "colour": "red"}]})
    sc = gfx.make_scene("clock", 1920, 1080, fmt="xrgb8888", **o)
    sc.set_lamps([True, False])
    sc.render(T - 12 * 3600 + 37.4).convert("RGB").save(out / "studio-clock.png", optimize=True)   # 15:23 in Amsterdam


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    out = Path(ap.parse_args().out)
    out.mkdir(parents=True, exist_ok=True)
    radar(out)
    cameras(out)
    studio(out)
    print(f"wrote {out}/radar.png (+ radar-tracker.png, radar-phosphor.png), {out}/cameras.jpg and {out}/studio-clock.png")


if __name__ == "__main__":
    main()
