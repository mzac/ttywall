"""The world map of the source pages (#744 satellites, #745 HF propagation): equirectangular, land filled, with day,
a twilight band and night computed from the clock. The land comes from the coastline of the bundled
``mapdata/world.bin`` (no other data). Pillow only, no network; nothing here knows where anybody is.

Use it on a ``wxcanvas.C`` canvas, in reference units::

    m = WorldMap(c, x, y, w, h, lat_top=85, lat_bot=-69)
    m.base(now)                      # day, twilight, night, land, coast, graticule
    m.sun_mark()                     # the point the sun stands over
    m.track([(lat, lon), ...], col)  # a path, broken at the map edge
    px, py = m.xy(lat, lon)

The land of one size is made once; the night shading once per five minutes."""
from __future__ import annotations

import threading
from functools import lru_cache
from typing import NamedTuple, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ttywall.core.astro import sun_altitude, sun_point
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.map import world

SEA_DAY, SEA_TWILIGHT, SEA_NIGHT = (23, 30, 42), (17, 22, 31), (11, 14, 21)
LAND_DAY, LAND_TWILIGHT, LAND_NIGHT = (44, 55, 72), (33, 41, 55), (25, 31, 42)
COAST = (78, 92, 116)


class Tones(NamedTuple):
    """The colours of one map look: (sea, land) of day, twilight and night, the coast, and the lines along the two
    boundaries (sunrise/sunset and the end of twilight; None: no line)."""
    day: tuple
    twilight: tuple
    night: tuple
    coast: tuple
    lines: tuple | None = None


TONES = Tones((SEA_DAY, LAND_DAY), (SEA_TWILIGHT, LAND_TWILIGHT), (SEA_NIGHT, LAND_NIGHT), COAST)
# where the grey line is the subject (#745): brighter day, a violet twilight band, near-black night, both edges drawn
TONES_GREYLINE = Tones(((40, 60, 92), (84, 108, 144)), ((50, 40, 70), (86, 72, 112)), ((7, 9, 15), (24, 29, 40)),
                       (108, 126, 156), ((228, 186, 110), (132, 112, 176)))
# the same for the red night look (#799): its filter lifts mid tones, so the day side starts darker (labels stay readable)
TONES_GREYLINE_RED = Tones(((56, 56, 56), (72, 72, 72)), ((44, 44, 44), (60, 60, 60)), ((7, 9, 15), (24, 29, 40)),
                           (100, 100, 100), ((228, 186, 110), (110, 110, 110)))
TWILIGHT_DEG = -6.0
NIGHT_STEP = 300                    # seconds between two night shadings (the terminator moves 0.25 degree a minute)
_lock = threading.Lock()            # several displays draw in their own threads: build the shared parts once


@lru_cache(maxsize=1)
def land_rings() -> list[list[tuple[float, float]]]:
    """Closed land outlines ``[(lat, lon), ...]`` joined from the chunked coastline of ``world.bin`` (a piece is
    stored once per cell it touches; chains that end on the antimeridian are closed along it, Antarctica around the
    pole)."""
    w = world()
    seen: set = set()
    segs: list = []
    for key in w.index:
        if key.startswith("coast:"):
            for s in w.block("coast", int(key.split(":")[1])):
                t = tuple(s)
                if t in seen or t[::-1] in seen:
                    continue
                seen.add(t)
                segs.append(list(s))
    ends: dict = {}
    for i, s in enumerate(segs):
        ends.setdefault(s[0], []).append(i)
        if s[-1] != s[0]:
            ends.setdefault(s[-1], []).append(i)
    used = [False] * len(segs)
    rings = []
    for i, s in enumerate(segs):
        if used[i]:
            continue
        used[i] = True
        ring = list(s)
        for _ in range(2):                      # forward, then backward
            while ring[0] != ring[-1]:
                nxt = next((j for j in ends.get(ring[-1], ()) if not used[j]), None)
                if nxt is None:
                    break
                used[nxt] = True
                t = segs[nxt]
                ring += t[1:] if t[0] == ring[-1] else t[::-1][1:]
            ring.reverse()
        if ring[0] != ring[-1]:
            a, b = ring[0], ring[-1]
            if abs(abs(a[1]) - 180) < 0.01 and abs(abs(b[1]) - 180) < 0.01 and a[1] * b[1] < 0:
                ring += [(-90.0, b[1]), (-90.0, a[1])]
            ring.append(ring[0])
        if len(ring) > 3:
            rings.append(ring)
    return rings


def _split_at_dateline(pts: list, lon0: float, span: float, shift: float, w: int) -> list:
    """The outline as open polylines without the segments that run along the antimeridian."""
    edges = [(lo - lon0 + span / 2 + shift) / span * w for lo in (-180.0, 180.0)]
    closed = pts + [pts[0]]
    out, run = [], [closed[0]]
    for a, b in zip(closed, closed[1:]):
        if any(abs(a[0] - e) < 0.5 and abs(b[0] - e) < 0.5 for e in edges):
            out.append(run)
            run = [b]
        else:
            run.append(b)
    out.append(run)
    return [r for r in out if len(r) > 1]


@lru_cache(maxsize=4)
def _land(w: int, h: int, lon0: float, lat_top: float, lat_bot: float, min_px: float, span: float = 360.0
          ) -> tuple[Image.Image, list[list[tuple[float, float]]]]:
    """The land mask of a ``w`` x ``h`` pixel map and its coast outlines in pixels (longitude wraps)."""
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    coast = []
    for ring in land_rings():
        for shift in (-360, 0, 360):
            pts: list[tuple[float, float]] = []
            lx = ly = -1e9
            for la, lo in ring:
                px = (lo - lon0 + span / 2 + shift) / span * w
                py = (lat_top - la) / (lat_top - lat_bot) * h
                if abs(px - lx) + abs(py - ly) >= min_px:
                    pts.append((px, py))
                    lx, ly = px, py
            if len(pts) < 3 or max(p[0] for p in pts) < 0 or min(p[0] for p in pts) > w:
                continue
            d.polygon(pts, fill=255)
            if span < 360:                  # a region across the date line: no line along the closing edge of a ring
                coast += _split_at_dateline(pts, lon0, span, shift, w)
            else:
                coast.append(pts)
    return mask, coast


@lru_cache(maxsize=3)
def _picture(w: int, h: int, lon0: float, lat_top: float, lat_bot: float, unit: float, bucket: int | None,
             tones: Tones = TONES, span: float = 360.0) -> Image.Image:
    """The map without anything on it: sea, land, coast, graticule and (with ``bucket``) day and night at that time.
    ``unit``: pixels per reference unit."""
    land, coast = _land(w, h, lon0, lat_top, lat_bot, max(1.0, 0.35 * unit), span)
    day_sea, day_land = tones.day
    img = Image.new("RGB", (w, h), day_sea)
    img.paste(day_land, (0, 0), land)
    if bucket is not None:
        sun = sun_point(bucket * NIGHT_STEP + NIGHT_STEP / 2)
        gw, gh = max(8, min(360, round(w / unit / 3))), max(8, min(180, round(h / unit / 3)))
        grid = Image.new("L", (gw, gh))
        cells = []
        for j in range(gh):
            la = lat_top - (j + 0.5) / gh * (lat_top - lat_bot)
            for i in range(gw):
                a = sun_altitude(la, lon0 - span / 2 + (i + 0.5) / gw * span, sun)
                cells.append(max(0, min(255, round((a + 18) / 36 * 255))))
        grid.putdata(cells)
        grid = grid.resize((w, h), Image.BICUBIC)
        edges = []
        for alt, (sea, ground) in ((0.0, tones.twilight), (TWILIGHT_DEG, tones.night)):
            limit = (alt + 18) / 36 * 255
            mask = grid.point(lambda v, lim=limit: 255 if v < lim else 0)
            img.paste(sea, (0, 0), mask)
            img.paste(ground, (0, 0), ImageChops.multiply(mask, land))
            if tones.lines:
                size = 2 * max(1, round(unit * 0.9)) + 1
                edges.append(ImageChops.difference(mask, mask.filter(ImageFilter.MaxFilter(size))))
    d = ImageDraw.Draw(img)
    width = max(1, round(unit * 0.8))
    step = 30 if span >= 200 else 15
    for lo in range(-180, 180, step):
        dl = (lo - lon0 + 180) % 360 - 180
        if abs(dl) > span / 2:
            continue
        x = (dl + span / 2) / span * w
        d.line([(x, 0), (x, h)], fill=wx.mix(day_sea, tones.coast, 0.16), width=width)
    for la in range(-90 if step < 30 else -60, 91, step):
        y = (lat_top - la) / (lat_top - lat_bot) * h
        d.line([(0, y), (w, y)], fill=wx.mix(day_sea, tones.coast, 0.28 if la == 0 else 0.16), width=width)
    for pts in coast:
        d.line(pts if span < 360 else pts + [pts[0]], fill=tones.coast, width=max(1, round(unit * 0.9)))
    if bucket is not None and tones.lines:
        for colour, edge in zip(tones.lines, edges):
            img.paste(colour, (0, 0), edge)
    return img


class WorldMap:
    """The map in the rectangle ``(x, y, w, h)`` of canvas ``c``: longitudes ``lon0`` +/- ``span``/2, latitudes
    ``lat_top`` down to ``lat_bot``."""

    def __init__(self, c: wx.C, x: float, y: float, w: float, h: float, lon0: float = 0.0, lat_top: float = 84.0,
                 lat_bot: float = -62.0, span: float = 360.0) -> None:
        self.c, self.x, self.y, self.w, self.h = c, x, y, w, h
        self.lon0, self.lat_top, self.lat_bot = float(lon0), float(lat_top), float(lat_bot)
        self.span = float(span)
        self.sun: tuple[float, float] | None = None

    def xy(self, lat: float, lon: float) -> tuple[float, float]:
        dl = (lon - self.lon0 + 180) % 360 - 180
        return (self.x + (dl + self.span / 2) / self.span * self.w,
                self.y + (self.lat_top - lat) / (self.lat_top - self.lat_bot) * self.h)

    def lat_lon(self, px: float, py: float) -> tuple[float, float]:
        return (self.lat_top - (py - self.y) / self.h * (self.lat_top - self.lat_bot),
                self.lon0 - self.span / 2 + (px - self.x) / self.w * self.span)

    def inside(self, lat: float, lon: float, pad: float = 0.0) -> bool:
        return self.y + pad <= self.xy(lat, lon)[1] <= self.y + self.h - pad

    def base(self, when: float | None = None, r: float = 10, tones: Tones = TONES) -> None:
        """Land, sea and graticule; with ``when`` (epoch seconds) day, twilight and night."""
        c = self.c
        size = (max(1, c.p(self.w)), max(1, c.p(self.h)))
        bucket = None if when is None else int(when // NIGHT_STEP)
        with _lock:
            img = _picture(*size, self.lon0, self.lat_top, self.lat_bot, round(c.K, 4), bucket, tones, self.span)
        if bucket is not None:
            self.sun = sun_point(bucket * NIGHT_STEP + NIGHT_STEP / 2)
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=c.p(r), fill=255)
        c.img.paste(img, c.pt(self.x, self.y), mask)
        c.d.rounded_rectangle([*c.pt(self.x, self.y), *c.pt(self.x + self.w, self.y + self.h)], radius=c.p(r),
                              outline=wx.CARD_EDGE, width=max(1, c.p(1)))

    def sun_mark(self, s: float = 11) -> tuple[float, float] | None:
        """The sun over its point (after ``base(when)``); returns where it was drawn, None when off the map."""
        if self.sun is None:
            return None
        x, y = self.xy(*self.sun)
        if not (self.y + 2 * s < y < self.y + self.h - 2 * s and self.x + 2 * s < x < self.x + self.w - 2 * s):
            return None
        wx.icon_sun(self.c, x, y, s * 4.2)
        return x, y

    def runs(self, latlons: Sequence[tuple[float, float]]) -> list[list[tuple[float, float]]]:
        """The path in pixels, cut where it leaves the map; a step across the left or right edge ends on the edge."""
        runs: list[list[tuple[float, float]]] = []
        run: list[tuple[float, float]] = []
        prev = None
        for la, lo in latlons:
            p = self.xy(la, lo)
            if prev is not None and abs(p[0] - prev[0]) > self.w / 2:          # around the back of the map
                right = prev[0] > p[0]
                nx = p[0] + self.w if right else p[0] - self.w
                edge = self.x + self.w if right else self.x
                y = prev[1] + (p[1] - prev[1]) * ((edge - prev[0]) / (nx - prev[0]) if nx != prev[0] else 0)
                if run and self.y <= y <= self.y + self.h:
                    run.append((edge, y))
                runs.append(run)
                run = [(self.x if right else self.x + self.w, y)] if self.y <= y <= self.y + self.h else []
            prev = p
            if self.y <= p[1] <= self.y + self.h:
                run.append(p)
            else:
                runs.append(run)
                run = []
        runs.append(run)
        return [r for r in runs if len(r) >= 2]

    def track(self, latlons: Sequence[tuple[float, float]], col: tuple, width: float = 2.0,
              dash: tuple[float, float] | None = None) -> None:
        for run in self.runs(latlons):
            if dash:
                P.dashed(self.c, run, col, width, dash[0], dash[1])
            else:
                self.c.line(run, col, width=width, round_cap=False)
