#!/usr/bin/env python3
"""The README pictures of the graphics pages, rendered by the same scenes a display in graphics mode shows.

Synthetic data only: the radar shows made-up traffic (tests/render/gfx/synth.py) around a public airport on the
bundled vector map; the camera page shows four CC0 photos from Wikimedia Commons (docs/images/src, credits in
docs/images/CREDITS.md), never a real camera; the studio clock shows a fixed moment; the internet graph is seeded random traffic.

The small pictures of "Add a source" (``src/ttywall/web/static/preview-<scene>.webp``) are made here too, from the
same synthetic data: run it again when a graphics page changes.

    PYTHONPATH=src .venv/bin/python scripts/gfx-screenshots.py [--out docs/images] [--previews-only]
"""
from __future__ import annotations

import argparse
import math
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "render" / "gfx"))

from PIL import Image, ImageDraw, ImageEnhance  # noqa: E402

import synth  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.core.pagescenes import SCENE_INFO  # noqa: E402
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


def graph(out: Path) -> None:
    """internet-graph.png: the ``graph`` widget as a pixel box over a whole 1080p screen, from synthetic WAN history
    (seeded random traffic: an evening swell, a few downloads and uploads, a latency bump, a little packet loss)."""
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins.base import PixelEnv
    from ttywall.plugins.unifi import parse_wan_history
    from ttywall.render.graphwidget import GraphWidget

    rnd = random.Random(7)
    end, hist = int(T) * 1000, []
    for i in range(289):
        x = i / 288
        evening = max(0.0, math.sin((x - 0.15) * math.pi * 1.5)) ** 2            # busier in the evening
        rx = 2e6 + evening * 18e6 * rnd.random() + (rnd.random() < 0.05) * rnd.uniform(40e6, 220e6)
        tx = 0.4e6 + rnd.random() * 1.5e6 + (rnd.random() < 0.03) * rnd.uniform(5e6, 14e6)
        bump = 28 if 205 <= i <= 212 else 0
        lat = 11 + rnd.random() * 4 + bump
        hist.append({"timestamp": end - (288 - i) * 300_000, "avg_rx_rate_bps": rx, "max_rx_rate_bps": rx * rnd.uniform(1.4, 2.6),
                     "avg_tx_rate_bps": tx, "max_tx_rate_bps": tx * rnd.uniform(1.3, 2.2), "avg_latency_ms": lat,
                     "max_latency_ms": lat * rnd.uniform(1.2, 2.0), "avg_packet_loss_pct": 2.0 if rnd.random() < 0.04 else 0.0})
    ser = parse_wan_history({"wan_activity": {"total_activity": {"history": hist}}})
    view = SourceView("wan", (), {"wan/ip": "203.0.113.7"}, SourceStatus(state=SourceState.FRESH, last_ok=T), T, "UTC", {x.name: x for x in ser})
    img = GraphWidget({}).render_pixels(view, PixelEnv(timezone="UTC"), 1920, 1080, T)
    img.save(out / "internet-graph.png", optimize=True)


def night_look(out: Path) -> None:
    """night-red.png: the energy page as a display with ``night: red`` gets it (half size, synthetic data)."""
    sys.path.insert(0, str(ROOT))
    from tests.render.gfx import energy_data
    from ttywall.render import gfx, night

    sc = gfx.make_scene("energy", 1920, 1080, fmt="xrgb8888", source="solar1")
    sc.night = True
    sc.set_data(energy_data.view())
    im = night.image(sc.render(energy_data.NOW), night.Look("red"))
    im.resize((960, 540), Image.LANCZOS).save(out / "night-red.png", optimize=True)


def _page_image(scene: str):
    """One full-screen source page at 1920x1080 from the synthetic data of its tests."""
    sys.path.insert(0, str(ROOT))
    from ttywall.render import gfx
    from tests.render.gfx import (energy_data, hfprop_data, observatory_data, satellites_data, starlink_data,
                                  tonight_data, transit_data, weather_data)

    if scene == "weather":
        sc = gfx.make_scene("weather", 1920, 1080, fmt="xrgb8888", style="dashboard", title="Northfield", tz="UTC")
        sc.set_data(weather_data.full(), None)
        return sc.render(weather_data.T)
    data = {"transit": transit_data, "energy": energy_data, "starlink": starlink_data, "satellites": satellites_data,
            "hfprop": hfprop_data, "observatory": observatory_data, "tonight": tonight_data}[scene]
    view = data.view(full=True) if scene == "observatory" else data.view()
    extra, companions = {}, None
    if scene == "tonight":  # the forecast, the passes and the space weather come from companion sources
        companions = {"conditions": data.cond_view(), "satellites": data.sats_view(), "space": data.space_view()}
        extra = {"pinned": data.PINNED, **{k: k for k in companions}}
    sc = gfx.make_scene(scene, 1920, 1080, fmt="xrgb8888", source=scene, **extra)
    sc.set_data(view)
    if companions:
        sc.set_companions(companions)
    return sc.render(data.NOW)


def previews(out: Path) -> None:
    """preview-<scene>.webp: the small pictures of "Add a source" (core/pagescenes.py SCENE_INFO), bundled with the
    web interface. 480x270, at most about 30 kB."""
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        radar(Path(tmp))
        cameras(Path(tmp))
        studio(Path(tmp))
        made = {"radar": Image.open(Path(tmp) / "radar.png"), "cameras": Image.open(Path(tmp) / "cameras.jpg"),
                "clock": Image.open(Path(tmp) / "studio-clock.png")}
        for scene in SCENE_INFO:
            im = made[scene] if scene in made else _page_image(scene)
            small = im.convert("RGB").resize((480, 270), Image.LANCZOS)
            for quality in (85, 75, 65, 55, 45):      # the best quality that fits
                small.save(out / f"preview-{scene}.webp", "WEBP", quality=quality, method=6)
                if (out / f"preview-{scene}.webp").stat().st_size <= 30_000:
                    break


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    ap.add_argument("--previews-only", action="store_true", help="only the small pictures of \"Add a source\"")
    ap.add_argument("--previews-out", default=str(ROOT / "src" / "ttywall" / "web" / "static"))
    args = ap.parse_args()
    previews(Path(args.previews_out))
    if args.previews_only:
        print(f"wrote {args.previews_out}/preview-<scene>.webp")
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    radar(out)
    cameras(out)
    studio(out)
    graph(out)
    night_look(out)
    print(f"wrote {out}/radar.png (+ radar-tracker.png, radar-phosphor.png), {out}/cameras.jpg and {out}/studio-clock.png and {out}/internet-graph.png and {out}/night-red.png")


if __name__ == "__main__":
    main()
