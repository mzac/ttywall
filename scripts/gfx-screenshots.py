#!/usr/bin/env python3
"""The pictures of the graphics pages in the README, docs/gallery.md and the docs pages, rendered by the same
scenes a display in graphics mode shows.

Synthetic data only: the radar shows made-up traffic (tests/render/gfx/synth.py) around a public airport on the
bundled vector map; the camera page shows four CC0 photos from Wikimedia Commons (docs/images/src, credits in
docs/images/CREDITS.md), never a real camera; the studio clock shows a fixed moment; the internet graph is seeded random traffic; the other pages and boxes
show the synthetic data of their tests (tests/render/gfx); the screensavers are drawn by the display client's own
code into a file that stands in for the framebuffer. Full pages are 1920x1080 WebP.

The small pictures of "Add a source" (``src/ttywall/web/static/preview-<scene>.webp``) are made here too, from the
same synthetic data: run it again when a graphics page changes. So are the pictures of the screensaver Preview
(``web/static/savers``): run it with ``--savers-only`` when the client's savers or a built-in palette change.

    PYTHONPATH=src .venv/bin/python scripts/gfx-screenshots.py [--out docs/images] [--previews-only | --savers-only]
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import io
import math
import random
import sys
import tempfile
import time
from datetime import datetime, timezone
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


def save(im: Image.Image, path: Path, quality: int = 88) -> None:
    """A small WebP: lossless when that is small (flat page art often is), else lossy."""
    im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "WEBP", lossless=True, quality=100, method=6)
    if buf.tell() > 120_000:
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=quality, method=6)
    path.write_bytes(buf.getvalue())


def radar(out: Path) -> None:
    """radar.webp: the default look (atc, square scope); radar-tracker.webp and radar-phosphor.webp: the other looks."""
    f = synth.facts(n=34, seed=11, range_nm=90, emergency=None)
    stride = len(f["tracks"]) // f["count"]
    trails = []
    for i in range(f["count"]):           # a short history behind each aircraft, along its track
        e, n, _alt, gs, trk = f["tracks"][i * stride:i * stride + 5]
        rad, step = math.radians(trk), max(1.5, gs / 120)
        for k in range(11, 0, -1):      # oldest first, as the source's trails are
            trails += [i, round(e - math.sin(rad) * step * k, 2), round(n - math.cos(rad) * step * k, 2)]
    f["trails"] = trails
    for look, name in (("atc", "radar.webp"), ("tracker", "radar-tracker.webp"), ("phosphor", "radar-phosphor.webp")):
        sc = RadarScene(1920, 1080, range_km=170, map="vector", look=look)
        sc.set_home(AIRPORT)
        sc.update(f, T)
        sc.set_alert(0, 0, False)
        sc.render(T + 0.4)
        im = sc.render(T + 2.6)
        if im.mode in ("L", "P"):             # the display applies the palette; here it is applied to the file
            im = im.convert("L").convert("P")
            im.putpalette(sc.palette())
        save(im, out / name)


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
    save(cs.render(T), out / "cameras.webp", quality=60)   # photos with sensor noise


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
    save(sc.render(T - 12 * 3600 + 37.4), out / "studio-clock.webp")   # 15:23 in Amsterdam


def graph(out: Path) -> None:
    """internet-graph.webp: the ``graph`` widget as a pixel box over a whole 1080p screen, from synthetic WAN history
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
    save(img, out / "internet-graph.webp")


def night_look(out: Path) -> None:
    """night-red.webp: the energy page as a display with ``night: red`` gets it (synthetic data)."""
    sys.path.insert(0, str(ROOT))
    from tests.render.gfx import energy_data
    from ttywall.render import gfx, night

    sc = gfx.make_scene("energy", 1920, 1080, fmt="xrgb8888", source="solar1")
    sc.night = True
    sc.set_data(energy_data.view())
    im = night.image(sc.render(energy_data.NOW), night.Look("red"))
    save(im, out / "night-red.webp")


def style_sample(out: Path) -> None:
    """style-sample.webp: the sample page of docs/design/style-guide.md (scripts/style_sample.py)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import style_sample as sample

    save(sample.picture(), out / "style-sample.webp")


def _page_image(scene: str, style: str = "dashboard"):
    """One full-screen source page at 1920x1080 from the synthetic data of its tests."""
    sys.path.insert(0, str(ROOT))
    from ttywall.render import gfx
    from tests.render.gfx import (seismo_data, makerspace_data, wordwall_data, bikeshare_data, birds_data, nowplaying_data, energy_data, garden_data, gridmix_data, hfprop_data, icinga_data, observatory_data, launches_data, onthisday_data, picture_data, prayer_data, rivers_data, rooms_data, satellites_data,
                                  counter_data, household_data, schoolday_data, scoreboard_data, ships_data, starlink_data, quakes_data, tides_data, tonight_data, transit_data, weather_data)

    if scene == "weather":
        sc = gfx.make_scene("weather", 1920, 1080, fmt="xrgb8888", style=style, title="Northfield", tz="UTC")
        sc.set_data(weather_data.full(), None)
        return sc.render(weather_data.T)
    if scene == "ships":  # an invented harbour, its map from a file
        with tempfile.TemporaryDirectory() as tmp:
            return ships_data.picture("busy", Path(tmp))
    if scene == "rooms":
        sc = gfx.make_scene("rooms", 1920, 1080, fmt="xrgb8888", source="rooms", title="Riverside Centre")
        sc.set_data(rooms_data.view())
        return sc.render(rooms_data.NOW)
    if scene == "news":  # invented feeds and headlines
        from tests.render.gfx import news_data
        return news_data.picture()
    if scene == "household":  # an invented family
        return household_data.picture()
    if scene == "makerspace":  # an invented workshop
        return makerspace_data.picture()
    if scene == "daypicture":  # an invented week at an invented place
        from tests.render.gfx import daypicture_data
        return daypicture_data.picture()
    if scene == "schoolday":  # an invented school
        return schoolday_data.picture()
    if scene == "wordwall":  # an invented list
        return wordwall_data.picture()
    if scene == "counter":  # an invented bakery
        sc = gfx.make_scene("counter", 1920, 1080, fmt="xrgb8888", title=counter_data.TITLE, tz="UTC",
                            hour_format="24h")
        sc.set_data(counter_data.view())
        return sc.render(counter_data.NOW)
    if scene == "scoreboard":  # invented teams; a display whose keyboard operates the board
        sc = gfx.make_scene("scoreboard", 1920, 1080, fmt="xrgb8888", title=scoreboard_data.TITLE, tz="UTC",
                            hour_format="24h")
        sc.set_data(scoreboard_data.view())
        sc.set_operable(True)
        return sc.render(scoreboard_data.NOW)
    if scene == "tides":  # several sources, and the page's own title
        now, options, view, companions = tides_data.page()
        sc = gfx.make_scene("tides", 1920, 1080, fmt="xrgb8888", **options)
        sc.set_data(view)
        sc.set_companions(companions)
        return sc.render(now)
    if scene == "museum":  # an invented painting, painted by the test data, of an invented museum
        from tests.render.gfx import museum_data
        sc = gfx.make_scene("museum", 1920, 1080, fmt="xrgb8888", source="museum", tz="UTC")
        sc.set_data(museum_data.view())
        sc.set_pictures(museum_data.pictures())
        return sc.render(museum_data.NOW)
    if scene == "picture":  # a globe drawn from the bundled coast lines, no real picture
        sc = gfx.make_scene("picture", 1920, 1080, fmt="xrgb8888", source="picture", tz="UTC")
        sc.set_data(picture_data.view())
        sc.set_pictures(picture_data.pictures())
        return sc.render(picture_data.NOW)
    data = {"bikeshare": bikeshare_data, "transit": transit_data, "energy": energy_data, "starlink": starlink_data, "satellites": satellites_data,
            "hfprop": hfprop_data, "observatory": observatory_data, "tonight": tonight_data, "quakes": quakes_data, "icinga": icinga_data,
            "onthisday": onthisday_data, "gridmix": gridmix_data, "rivers": rivers_data, "prayer": prayer_data, "garden": garden_data, "launches": launches_data, "birds": birds_data, "nowplaying": nowplaying_data, "seismo": seismo_data}[scene]
    view = data.view(full=True) if scene == "observatory" else data.view()
    extra, companions = {}, None
    if scene == "tonight":  # the forecast, the passes and the space weather come from companion sources
        companions = {"conditions": data.cond_view(), "satellites": data.sats_view(), "space": data.space_view()}
        extra = {"pinned": data.PINNED, **{k: k for k in companions}}
    if scene == "seismo":    # the earthquake marks come from a hazards source
        companions, extra = {"hazards": data.hazards_view()}, {"hazards": "hazards"}
    if scene == "observatory":    # the planets and the Moon come from a sky source
        companions, extra = {"sky": data.sky_view()}, {"sky": "sky"}
    sc = gfx.make_scene(scene, 1920, 1080, fmt="xrgb8888", source=scene, **extra)
    sc.set_data(view)
    if companions:
        sc.set_companions(companions)
    return sc.render(data.NOW)


def ships_box(out: Path) -> None:
    """ships-box.webp: the ``ais.chart`` box on the invented harbour."""
    sys.path.insert(0, str(ROOT))
    from tests.render.gfx import ships_data as data
    from ttywall.plugins import _adsb
    from ttywall.plugins._ais_chart import ChartWidget
    from ttywall.plugins.base import PixelEnv

    with tempfile.TemporaryDirectory() as tmp:
        w = ChartWidget({"map_file": data.write_map(Path(tmp)), "offset": data.CENTRE_OFFSET,
                         "title": "Greyholm Harbour"})
        env, view = PixelEnv(source="ais"), data.view()
        _adsb.remember_home("ais", (0.0, 0.0))
        w.render_pixels(view, env, 960, 540, data.NOW)     # starts the map extract
        w._area.thread.join(30)
        save(w.render_pixels(view, env, 960, 540, data.NOW), out / "ships-box.webp")
        _adsb.remember_home("ais", None)


def pages(out: Path) -> None:
    """<scene>.webp for the source pages (radar, cameras and the studio clock are made above), weather-pro.webp too."""
    for scene in SCENE_INFO:
        if scene not in ("radar", "cameras", "clock", "photos"):
            save(_page_image(scene), out / f"{scene}.webp")
    save(_page_image("weather", "pro"), out / "weather-pro.webp")


def boxes(out: Path) -> None:
    """<name>-box.webp: the pixel box of a source's widget, as a graphics display draws it on a text page."""
    sys.path.insert(0, str(ROOT))
    from tests.render.gfx import (energy_data, gridmix_data, hfprop_data, icinga_data, observatory_data, satellites_data, skycast_data,
                                  space_data, starlink_data, tides_data, tonight_data, transit_data)
    from tests.render.gfx import duedates_data
    from ttywall.plugins.base import PixelEnv
    from ttywall.plugins.due_dates import DueDatesPlugin
    from ttywall.plugins.energy import EnergyPlugin
    from ttywall.plugins.gridmix import GridMixPlugin
    from ttywall.plugins.hazards import HazardsPlugin
    from ttywall.plugins.hfprop import HfPropPlugin
    from ttywall.plugins.icinga import IcingaPlugin
    from ttywall.plugins.observatory import ObservatoryPlugin
    from ttywall.plugins.satellites import SatellitesPlugin
    from ttywall.plugins.sky import SkyPlugin
    from ttywall.plugins.skycast import SkycastPlugin
    from ttywall.plugins.starlink import StarlinkPlugin
    from ttywall.plugins.tides import TidesPlugin
    from ttywall.plugins.transit import TransitPlugin

    for name, plugin, widget, data, size in (
            ("transit", TransitPlugin, "board", transit_data, (960, 420)),
            ("energy", EnergyPlugin, "flow", energy_data, (960, 540)),
            ("tides", TidesPlugin, "board", tides_data, (960, 540)),
            ("gridmix", GridMixPlugin, "mix", gridmix_data, (960, 540)),
            ("starlink", StarlinkPlugin, "status", starlink_data, (960, 420)),
            ("satellites", SatellitesPlugin, "sky", satellites_data, (640, 640)),
            ("hfprop", HfPropPlugin, "bands", hfprop_data, (960, 420)),
            ("icinga", IcingaPlugin, "status", icinga_data, (960, 540)),
            ("tonight", SkyPlugin, "tonight", tonight_data, (960, 420)),
            ("altitude", SkyPlugin, "altitude", tonight_data, (1260, 360)),
            ("space", HazardsPlugin, "space", space_data, (960, 340)),
            ("passes", SatellitesPlugin, "passes", satellites_data, (620, 400)),
            ("planets", SkyPlugin, "planets", tonight_data, (620, 400)),
            ("skycast-hours", SkycastPlugin, "hours", skycast_data, (1260, 180)),
            ("skycast-outlook", SkycastPlugin, "outlook", skycast_data, (620, 140)),
            ("skycast-now", SkycastPlugin, "now", skycast_data, (620, 140)),
            ("due-dates", DueDatesPlugin, "list", duedates_data, (960, 420)),
            ("guiding", ObservatoryPlugin, "guiding", observatory_data, (800, 540)),
            ("pointing", ObservatoryPlugin, "pointing", observatory_data, (960, 540))):
        w, env = plugin.widgets[widget]({}), PixelEnv(timezone="UTC")
        view = data.view()
        if w.pixel_state(view, env, data.NOW) is None:
            raise SystemExit(f"{name}: the box has no picture for this data")
        save(w.render_pixels(view, env, *size, data.NOW), out / f"{name}-box.webp")


def games(out: Path) -> None:
    """games.webp: the three games as a graphics display draws the inside of their frame."""
    from ttywall.core.games.maze import Maze
    from ttywall.core.games.paddle import Paddle
    from ttywall.core.games.snake import Snake
    from ttywall.plugins.base import PixelEnv
    from ttywall.render.gamewidget import GamePixels

    w, h = 30, 20                                        # game cells: square, 16 pixels
    snake, paddle, maze = Snake(w, h, seed=4, walls=False), Paddle(w, h, seed=2), Maze(w, h, seed=7)
    for eng in (snake, paddle, maze):
        eng.start()
    for turn in ("up", "right", "down", "left", "up"):   # a longer snake that has been around
        snake.food = ((snake.body[0][0] + snake.dir[0]) % w, (snake.body[0][1] + snake.dir[1]) % h)
        snake.tick()
        snake.key(turn)
        for _ in range(3):
            snake.tick()
    for _ in range(19):
        paddle.tick()
    for turn in ("right", "down", "right", "down"):
        maze.key(turn)
        maze.tick()
        maze.tick()
    sheet = Image.new("RGB", (w * 32 * 3 // 2 + 16, h * 16), (60, 60, 60))
    for i, (name, eng, cells) in enumerate((("snake", snake, (w * 2, h)), ("paddle", paddle, (w * 2, h)),
                                            ("maze", maze, ((w - 2) * 2, h - 2)))):
        pic = GamePixels(name, eng.frame(), cells).render_pixels(None, PixelEnv(), cells[0] * 8, cells[1] * 16, 0.0)
        sheet.paste(pic, (i * (w * 16 + 8) + (w * 16 - pic.width) // 2, (h * 16 - pic.height) // 2))
    save(sheet, out / "games.webp")


SAVERS = ("starfield", "wireframe", "rain", "bounce", "clock", "snow")   # six of those the display draws itself
PALETTE = ("000000", "cc0000", "4e9a06", "c4a000", "3465a4", "75507b", "06989a", "d3d7cf",
           "555753", "ef2929", "8ae234", "fce94f", "729fcf", "ad7fa8", "34e2e2", "eeeeec")


SAVERS_2 = ("life", "pipes", "maze", "aquarium", "flyby", "boids", "polylines", "ant", "fire", "plasma")


def _client():
    loader = importlib.machinery.SourceFileLoader("ttywall_tty", str(ROOT / "client" / "ttywall-tty"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    tt = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = tt
    loader.exec_module(tt)
    sys.path.insert(0, str(ROOT))
    from tests.client.gfxfake import make_fb

    return tt, make_fb


def _saver_shot(tt, make_fb, tmp: str, style: str, colours: list, w: int, h: int) -> Image.Image:
    """One still of a pixel saver, after it has run for a while."""
    fb, path = make_fb(tt, Path(tmp), w, h, "xrgb8888")
    msg = {"style": style, "seed": 7, "speed": "normal", "fps": 30, "t": T, "tz": 0, "clock": "24h",
           "since": T - 3600, "crit": 0, "other": 0, "colours": colours}
    now = [100.0]
    saver = tt.LocalSaver(tt.SaverCanvas(fb, 0), tt.parse_saver(msg), clock=lambda: now[0])
    for _ in range(400 if style in ("pipes", "maze", "ant") else 160):
        now[0] += 0.05
        saver.frame()
    if style == "scribe":       # later: it knows a few characters and is well into the next one
        s = saver.saver
        while not (len(s.memory) >= 6 and s.phase == "write" and s.tries >= 2 and s.since > 2.5):
            now[0] += 0.05
            saver.frame()
    if style == "orb":          # later: a thought is on its way, rays and all
        s = saver.saver
        while not (s.thoughts >= 2 and s.phase == "think" and s.since > 4.0):
            now[0] += 1 / 30
            saver.frame()
    data = path.read_bytes()
    fb.close()
    return Image.frombuffer("RGB", (w, h), data[:fb.stride * h], "raw", "BGRX", fb.stride, 1).copy()


def saver_previews(out: Path) -> None:
    """savers/<style>-<theme>.webp: what the screensaver Preview of the web interface shows for a display in graphics
    mode, one still per pixel saver and built-in theme, drawn by the client at full HD and scaled down."""
    from ttywall.render import themes as T_
    from ttywall.web.clientpack import saver_pictures_digest

    tt, make_fb = _client()
    out = out / "savers"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for theme in T_.BUILTIN.values():
            if T_.for_saver(theme) is not theme:    # a light theme: the display draws in the default colours
                continue
            remap = theme.remap()
            colours = [theme.palette[remap[i]].lstrip("#").lower() for i in range(16)]
            for style in tt.SAVER_STYLES:
                im = _saver_shot(tt, make_fb, tmp, style, colours, 1920, 1080)
                im.resize((480, 270), Image.LANCZOS).save(out / f"{style}-{theme.id}.webp", "WEBP", quality=80, method=6)
    (out / "source.sha256").write_text(saver_pictures_digest(T_, ROOT / "client") + "\n")


def savers(out: Path) -> None:
    """screensavers-pixels.webp and -2.webp: pixel screensavers, two across, drawn by the client's
    ``LocalSaver`` into a plain file that stands in for /dev/fb0."""
    tt, make_fb = _client()
    for name, styles in (("screensavers-pixels.webp", SAVERS), ("screensavers-pixels-2.webp", SAVERS_2)):
        _saver_sheet(tt, make_fb, styles, out / name)
    for style in ("scribe", "orb"):
        with tempfile.TemporaryDirectory() as tmp:
            shot = _saver_shot(tt, make_fb, tmp, style, list(PALETTE), 1920, 1080)
        save(shot.resize((960, 540), Image.LANCZOS), out / f"screensaver-{style}.webp")


def _saver_sheet(tt, make_fb, styles: tuple, path_out: Path) -> None:
    w, h, gap, shots = 960, 540, 6, []
    with tempfile.TemporaryDirectory() as tmp:
        for style in styles:
            shots.append(_saver_shot(tt, make_fb, tmp, style, list(PALETTE), w, h))
    cols, rows = 2, len(shots) // 2
    sheet = Image.new("RGB", (cols * w + gap, rows * h + (rows - 1) * gap), (90, 90, 90))
    for i, im in enumerate(shots):
        sheet.paste(im, ((i % cols) * (w + gap), (i // cols) * (h + gap)))
    save(sheet.resize((sheet.width // 2, sheet.height // 2), Image.LANCZOS), path_out)


def photo_page(out: Path) -> None:
    """photos.webp: the photo page with a CC0 picture (cut to 4:5, so that the blurred background shows)."""
    from ttywall.core.photos import PhotoFrame, PhotoState
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins.base import Photo
    from ttywall.render import gfx

    im = Image.open(ROOT / "docs" / "images" / "src" / "camera-front-yard.jpg").convert("RGB")
    w = im.height * 4 // 5
    left = (im.width - w) * 2 // 3
    sc = gfx.make_scene("photos", 1920, 1080, fmt="xrgb8888", source="album")
    sc.set_data(SourceView("album", (), {}, SourceStatus(state=SourceState.FRESH, last_ok=T), T))
    sc.set_photos(PhotoState(PhotoFrame(im.crop((left, 0, left + w, im.height)), Photo("example"), 1), 12, 3))
    save(sc.render(T), out / "photos.webp", quality=80)


def photo_layouts(out: Path) -> None:
    """photos-pair.webp and photos-frame.webp: the layouts ``pair`` and ``frame`` with the same CC0 pictures."""
    from ttywall.core.photos import PhotoFrame, PhotoState
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins.base import Photo
    from ttywall.render import gfx

    def load(name: str) -> Image.Image:
        return Image.open(ROOT / "docs" / "images" / "src" / f"camera-{name}.jpg").convert("RGB")

    def upright(im: Image.Image) -> Image.Image:
        w = im.height * 2 // 3
        left = (im.width - w) // 2
        return im.crop((left, 0, left + w, im.height))

    def view(facts: dict) -> SourceView:
        return SourceView("x", (), facts, SourceStatus(state=SourceState.FRESH, last_ok=T), T)

    def four_to_three(im: Image.Image) -> Image.Image:
        w = im.height * 4 // 3
        left = (im.width - w) // 2
        return im.crop((left, 0, left + w, im.height))

    at = datetime(2026, 12, 30, 9, 24, tzinfo=timezone.utc).timestamp()
    pair = PhotoFrame(upright(load("front-yard")), Photo("a"), 1, partner=upright(load("street")), partner_photo=Photo("b"))
    for name, frame, options in (("photos-pair", pair, {}),
                                 ("photos-frame", PhotoFrame(four_to_three(load("driveway")), Photo("c"), 1),
                                  {"layout": "frame", "weather": "x"})):
        sc = gfx.make_scene("photos", 1920, 1080, fmt="xrgb8888", source="x", tz="UTC", **options)
        sc.set_data(view({}))
        sc.set_companions({"weather": view({"temperature": 4, "condition_code": "partly_cloudy"})})
        sc.set_photos(PhotoState(frame, 12, 3))
        save(sc.render(at), out / f"{name}.webp", quality=80)


def photo_walls(out: Path) -> None:
    """photos-collage.webp, photos-polaroids.webp and photos-filmstrip.webp, from the CC0 pictures of docs/images/src."""
    import dataclasses

    from ttywall.core import photowall
    from ttywall.core.photos import PhotoFrame, PhotoState, Tile
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins.base import Photo
    from ttywall.render import gfx

    def tiles(*names: str) -> list:
        return [Tile(Image.open(ROOT / "docs" / "images" / "src" / f"{n}.jpg").convert("RGB"), Photo(n), i, slot=i)
                for i, n in enumerate(names)]

    collage = tiles("photo-matterhorn", "photo-tower", "photo-lotus", "camera-street", "photo-nyhavn")
    boxes = photowall.arrange(tuple(t.image.size for t in collage), 1.78)[0]
    collage = [dataclasses.replace(t, box=b) for t, b in zip(collage, boxes)]
    strip = tiles("photo-kingfisher", "photo-matterhorn", "photo-nyhavn", "photo-lotus", "photo-tower", "photo-cat")
    walls = {"collage": collage, "polaroids": tiles("photo-nyhavn", "photo-cat", "photo-lotus", "photo-tower"),
             "filmstrip": strip[1:]}
    for layout, shown in walls.items():
        first = strip[0] if layout == "filmstrip" else shown[0]
        sc = gfx.make_scene("photos", 1920, 1080, fmt="xrgb8888", source="x", tz="UTC", layout=layout)
        sc.set_data(SourceView("x", (), {}, SourceStatus(state=SourceState.FRESH, last_ok=T), T))
        sc.set_photos(PhotoState(PhotoFrame(first.image, first.photo, 1, wall=layout, tiles=tuple(shown)), 12, 3))
        save(sc.render(T), out / f"photos-{layout}.webp", quality=72)


def photo_boxes(out: Path) -> None:
    """photos-box.webp: the boxes ``immich.photo`` and ``immich.strip`` of an ordinary page, from the CC0 pictures."""
    from types import SimpleNamespace

    from ttywall.core.photos import PhotoFrame, PhotoState, Tile
    from ttywall.core.state import SourceState, SourceStatus, SourceView
    from ttywall.plugins._photobox import PhotoWidget, StripWidget
    from ttywall.plugins.base import Photo, PixelEnv

    def tile(name: str, slot: int = 0) -> Tile:
        return Tile(Image.open(ROOT / "docs" / "images" / "src" / f"{name}.jpg").convert("RGB"), Photo(name), slot, slot=slot)

    view = SourceView("album", (), {}, SourceStatus(state=SourceState.FRESH, last_ok=T), T)
    sheet = Image.new("RGB", (1280, 720), (0, 0, 0))
    for widget, names, at, size in (
            (PhotoWidget(), ("photo-matterhorn",), (0, 0), (1280, 450)),
            (StripWidget({"count": 4}), ("photo-nyhavn", "photo-cat", "photo-lotus", "photo-tower"), (0, 458), (1280, 262))):
        tiles = tuple(tile(n, i) for i, n in enumerate(names))
        state = PhotoState(PhotoFrame(tiles[0].image, tiles[0].photo, 1, wall="row", tiles=tiles), 12, 3)
        env = PixelEnv(source="album", photos=SimpleNamespace(drawn=lambda *_a, _s=state: _s))
        sheet.paste(widget.render_pixels(view, env, *size, T), at)
    save(sheet, out / "photos-box.webp", quality=75)


def previews(out: Path) -> None:
    """preview-<scene>.webp: the small pictures of "Add a source" (core/pagescenes.py SCENE_INFO), bundled with the
    web interface. 480x270, at most about 30 kB."""
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        radar(Path(tmp))
        cameras(Path(tmp))
        studio(Path(tmp))
        photo_page(Path(tmp))
        made = {"photos": Image.open(Path(tmp) / "photos.webp"), "radar": Image.open(Path(tmp) / "radar.webp"), "cameras": Image.open(Path(tmp) / "cameras.webp"),
                "clock": Image.open(Path(tmp) / "studio-clock.webp")}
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
    ap.add_argument("--savers-only", action="store_true", help="only the pictures of the screensaver preview")
    ap.add_argument("--previews-out", default=str(ROOT / "src" / "ttywall" / "web" / "static"))
    args = ap.parse_args()
    if args.savers_only:
        saver_previews(Path(args.previews_out))
        return
    previews(Path(args.previews_out))
    if args.previews_only:
        print(f"wrote {args.previews_out}/preview-<scene>.webp")
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    radar(out)
    cameras(out)
    studio(out)
    photo_page(out)
    photo_layouts(out)
    photo_walls(out)
    photo_boxes(out)
    graph(out)
    night_look(out)
    style_sample(out)
    pages(out)
    boxes(out)
    ships_box(out)
    games(out)
    savers(out)
    saver_previews(Path(args.previews_out))
    print(f"wrote the pictures to {out}")


if __name__ == "__main__":
    main()
