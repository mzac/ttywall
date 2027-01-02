"""Weather pictures for the pixel boxes of the weather widgets (#564, docs/design/weather-graphics.md): wind compass,
thermometer, windsock, barometer and humidity dials, rain gauge, UV meter and anemometer. Pillow only, no I/O; every
function is a pure function of its arguments (and ``now`` for the moving parts) and runs in the gfx worker thread via
``render/wxwidgets.WxBox.render_pixels``.

Everything is drawn in a reference size per widget (``Art``: coordinates in reference units, centred and scaled to
the box) at 3x (2x for moving parts) with flat fills and reduced with LANCZOS: anti-aliased without gradients, so the
picture survives RGB565. A box that is too small for text draws the shapes only. ``d`` holds the values the widget
read (``None`` = no value: the widget draws its empty face with ``---``). The fixed scales (temperature, UV, Beaufort,
rain rate) are the ones of the design; structure colours come from the display's text colours (``Pal``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx import scene

RGB = tuple[int, int, int]
MIN_TEXT_PX = 8     # a label smaller than this on screen is left out (unreadable on a console framebuffer)

TEMP_STOPS = [(-10.0, (123, 92, 214)), (0.0, (47, 125, 225)), (10.0, (63, 181, 165)), (20.0, (242, 194, 48)),
              (30.0, (240, 123, 31)), (38.0, (215, 38, 43))]
BFT_COL: list[RGB] = [(140, 150, 166), (130, 206, 240), (96, 196, 232), (78, 204, 178), (112, 212, 110), (176, 222, 72),
                      (236, 220, 60), (250, 180, 50), (250, 132, 44), (240, 82, 44), (222, 44, 64), (200, 44, 124),
                      (170, 54, 196)]
UV_COL: list[tuple[int, RGB]] = [(0, (78, 190, 90)), (3, (246, 216, 50)), (6, (245, 140, 34)), (8, (232, 60, 46)),
                                 (11, (172, 100, 222))]
UV_WORD = [(0, "Low"), (3, "Moderate"), (6, "High"), (8, "Very high"), (11, "Extreme")]
RAIN_BANDS: list[tuple[float, str, RGB]] = [(0.0, "Dry", (110, 122, 140)), (0.01, "Light", (142, 203, 255)),
                                            (2.6, "Moderate", (47, 125, 225)), (7.7, "Heavy", (242, 194, 48)),
                                            (50.0, "Violent", (192, 60, 207))]
# the rain-rate bands in mm/h: a rate over the edge of the band is in it (AMS: light < 2.5, moderate < 7.6, heavy < 50)
GOOD, WARN, CRIT = (96, 214, 128), (255, 176, 60), (255, 84, 72)
HOT, COLD, FEELS = (255, 118, 96), (96, 196, 255), (255, 186, 82)
PRESS, HUMID, RAIN = (176, 148, 255), (72, 206, 190), (82, 156, 255)
SOCK_A, SOCK_B = (255, 106, 0), (240, 242, 246)


def mix(a: RGB, b: RGB, t: float) -> RGB:
    return (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t), round(a[2] + (b[2] - a[2]) * t))


def scale_col(stops: Sequence[tuple[float, RGB]], v: float) -> RGB:
    if v <= stops[0][0]:
        return stops[0][1]
    for (v0, c0), (v1, c1) in zip(stops, stops[1:]):
        if v <= v1:
            return mix(c0, c1, (v - v0) / (v1 - v0))
    return stops[-1][1]


def temp_colour(celsius: float) -> RGB:
    return scale_col(TEMP_STOPS, celsius)


def uv_band(uv: float) -> tuple[RGB, str]:
    col, word = UV_COL[0][1], UV_WORD[0][1]
    for lo, c in UV_COL:
        if uv >= lo:
            col = c
    for lo, w in UV_WORD:
        if uv >= lo:
            word = w
    return col, word


def rain_band(rate_mm_h: float) -> tuple[str, RGB]:
    out = RAIN_BANDS[0]
    for b in RAIN_BANDS:
        if rate_mm_h >= b[0]:
            out = b
    return out[1], out[2]


@dataclass(frozen=True)
class Pal:
    """Structure colours from the display's text colours (``PixelEnv``): text, label, dim, track, background."""

    fg: RGB
    bg: RGB
    accent: RGB

    @property
    def label(self) -> RGB:
        return mix(self.fg, self.bg, 0.42)

    @property
    def dim(self) -> RGB:
        return mix(self.fg, self.bg, 0.62)

    @property
    def track(self) -> RGB:
        return mix(self.fg, self.bg, 0.84)

    @property
    def soft(self) -> RGB:
        return mix(self.fg, self.bg, 0.18)

    @property
    def face(self) -> RGB:
        return mix(self.fg, self.bg, 0.93)


def pol(cx: float, cy: float, r: float, bearing: float) -> tuple[float, float]:
    a = math.radians(bearing)
    return cx + r * math.sin(a), cy - r * math.cos(a)


class Art:
    """A supersampled drawing in reference units: ``(rw, rh)`` is scaled to fit the ``w`` x ``h`` box and centred."""

    def __init__(self, w: int, h: int, bg: RGB, ref: tuple[float, float], ss: int = 3) -> None:
        self.w, self.h, self.ss = max(1, w), max(1, h), ss
        self.k = min(self.w / ref[0], self.h / ref[1])
        self.ox = (self.w - ref[0] * self.k) / 2
        self.oy = (self.h - ref[1] * self.k) / 2
        self.bg = bg
        self.img = Image.new("RGB", (self.w * ss, self.h * ss), bg)
        self.d = ImageDraw.Draw(self.img)

    def X(self, x: float) -> float:
        return (self.ox + x * self.k) * self.ss

    def Y(self, y: float) -> float:
        return (self.oy + y * self.k) * self.ss

    def S(self, v: float) -> float:
        return v * self.k * self.ss

    def rect(self, x: float, y: float, w: float, h: float, fill: RGB | None, r: float = 0, outline: RGB | None = None,
             width: float = 1) -> None:
        x0, y0 = self.X(x), self.Y(y)
        box = [x0, y0, max(x0, self.X(x + w) - 1), max(y0, self.Y(y + h) - 1)]
        ow = max(1, round(self.S(width))) if outline else 0
        if r > 0:
            self.d.rounded_rectangle(box, radius=self.S(r), fill=fill, outline=outline, width=ow)
        else:
            self.d.rectangle(box, fill=fill, outline=outline, width=ow)

    def circle(self, cx: float, cy: float, r: float, fill: RGB | None = None, outline: RGB | None = None,
               width: float = 1) -> None:
        self.ellipse(cx, cy, r, r, fill, outline, width)

    def ellipse(self, cx: float, cy: float, rx: float, ry: float, fill: RGB | None = None, outline: RGB | None = None,
                width: float = 1) -> None:
        self.d.ellipse([self.X(cx - rx), self.Y(cy - ry), self.X(cx + rx), self.Y(cy + ry)], fill=fill, outline=outline,
                       width=max(1, round(self.S(width))) if outline else 0)

    def poly(self, pts: Sequence[tuple[float, float]], fill: RGB | None, outline: RGB | None = None, width: float = 1) -> None:
        self.d.polygon([(self.X(x), self.Y(y)) for x, y in pts], fill=fill, outline=None)
        if outline:
            q = [(self.X(x), self.Y(y)) for x, y in pts]
            self.d.line(q + [q[0]], fill=outline, width=max(1, round(self.S(width))), joint="curve")

    def line(self, pts: Sequence[tuple[float, float]], fill: RGB, width: float = 1, cap: bool = True) -> None:
        q = [(self.X(x), self.Y(y)) for x, y in pts]
        wd = max(1, round(self.S(width)))
        self.d.line(q, fill=fill, width=wd, joint="curve")
        if cap and wd >= 3:
            for x, y in (pts[0], pts[-1]):
                self.circle(x, y, width / 2, fill=fill)

    def arc(self, cx: float, cy: float, r: float, b0: float, b1: float, width: float, fill: RGB, caps: bool = False) -> None:
        """An arc along compass bearings ``b0`` -> ``b1`` (clockwise, 0 = up); ``r`` is the middle of the band."""
        if b1 - b0 <= 0.01:
            return
        big = r + width / 2
        self.d.arc([self.X(cx - big), self.Y(cy - big), self.X(cx + big), self.Y(cy + big)], b0 - 90, b1 - 90, fill=fill,
                   width=max(1, round(self.S(width))))
        if caps:
            for b in (b0, b1):
                x, y = pol(cx, cy, r, b)
                self.circle(x, y, width / 2, fill=fill)

    def _font(self, size: float, bold: bool):  # noqa: ANN202
        return scene.font(max(6, round(size * self.k * self.ss)), bold)

    def tw(self, s: str, size: float, bold: bool = False) -> float:
        """Width of ``s`` in reference units."""
        return self._font(size, bold).getlength(s) / (self.k * self.ss)

    def text(self, x: float, y: float, s: str, size: float, fill: RGB, anchor: str = "ls", bold: bool = False) -> float:
        """Draw ``s`` (baseline ``y`` for the ``s`` anchors); nothing when it would be under ``MIN_TEXT_PX`` on screen."""
        if size * self.k < MIN_TEXT_PX:
            return 0.0
        self.d.text((self.X(x), self.Y(y)), s, font=self._font(size, bold), fill=fill, anchor=anchor)
        return self.tw(s, size, bold)

    def fit(self, s: str, size: float, max_w: float, bold: bool = False) -> float:
        """``size`` or smaller so that ``s`` is at most ``max_w`` reference units wide."""
        w = self.tw(s, size, bold)
        return size if w <= max_w or w <= 0 else size * max_w / w

    def done(self) -> Image.Image:
        if self.ss == 1:
            return self.img
        return self.img.resize((self.w, self.h), Image.Resampling.LANCZOS)


def tri(a: Art, cx: float, cy: float, s: float, up: bool, fill: RGB) -> None:
    d = -1 if up else 1
    a.poly([(cx, cy + d * s / 2), (cx - s / 2, cy - d * s / 2), (cx + s / 2, cy - d * s / 2)], fill)


def num_text(v: float | None, digits: int = 0) -> str:
    if v is None:
        return "---"
    s = f"{v:.{digits}f}"
    return s[1:] if s.startswith("-") and not s.strip("-0.") else s


# ---- wind compass ------------------------------------------------------------------------------------------------


def compass(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """16-point rose: an arrow on the rim at the direction the wind comes from pointing inward, the speed large in
    the middle, a Beaufort-coloured speed ring (gust tick bright, lull tick dim) and the 10 minute spread of directions.
    ``d``: ``speed gust lull`` (display unit), ``unit``, ``dir`` (None = calm or unknown), ``calm``, ``vrb``,
    ``bft`` (force), ``bft_edges`` (edges of the forces in the display unit), ``vmax``, ``spread`` (lo, hi) or None,
    ``point`` (name of the direction)."""
    a = Art(w, h, pal.bg, (600, 600))
    cx = cy = 300.0
    R, rim = 262.0, 222.0
    v, g, lo = d.get("speed"), d.get("gust"), d.get("lull")
    vmax = float(d.get("vmax") or 1.0)
    b0, span = 210.0, 300.0
    col = BFT_COL[int(d.get("bft") or 0)] if v is not None else pal.dim

    def sb(x: float) -> float:
        return b0 + min(max(x, 0.0), vmax) / vmax * span

    edges = [0.0, *d.get("bft_edges", ()), 1e9]
    for i in range(len(edges) - 1):                           # the scale: every force in its colour, faint
        e0, e1 = edges[i], min(edges[i + 1], vmax)
        if e0 >= vmax:
            break
        a.arc(cx, cy, R, sb(e0) + 0.6, sb(e1) - 0.6, 22, mix(BFT_COL[i], pal.bg, 0.82))
    if v is not None:
        for top, strength in ((g, 0.55), (v, 0.0)):         # gust range (lighter), then the speed fill
            if top is None:
                continue
            for i in range(len(edges) - 1):
                e0, e1 = edges[i], min(edges[i + 1], top)
                if e0 < e1:
                    a.arc(cx, cy, R, sb(e0) + 0.6, sb(e1) - 0.6, 22, mix(BFT_COL[i], pal.bg, strength))
        for x, tc, wd in ((g, pal.fg, 6), (lo, pal.label, 5)):
            if x is not None:
                a.line([pol(cx, cy, R - 22, sb(x)), pol(cx, cy, R + 22, sb(x))], tc, wd, cap=False)
        if vmax and v > vmax:
            a.text(*pol(cx, cy, R + 38, sb(vmax)), "+", 30, col, "mm", True)
    # the face
    a.circle(cx, cy, rim + 1, fill=pal.face)
    sp = d.get("spread")
    if sp and v is not None and not d.get("calm"):
        lo_b, hi_b = sp
        if hi_b < lo_b:
            hi_b += 360
        a.arc(cx, cy, rim - 17, lo_b, hi_b, 30, mix(col, pal.bg, 0.6))
    a.circle(cx, cy, rim, outline=pal.dim, width=3)
    for b in range(0, 360, 10):
        major, inter = b % 90 == 0, b % 45 == 0
        ln = 26 if major else 17 if inter else 9
        a.line([pol(cx, cy, rim, b), pol(cx, cy, rim - ln, b)], pal.fg if major else pal.label if inter else pal.dim,
               4 if inter else 2.5, cap=False)
    bearing = d.get("dir")
    for i, lab in enumerate(("N", "NE", "E", "SE", "S", "SW", "W", "NW")):
        b = i * 45
        if bearing is not None and abs((b - bearing + 180) % 360 - 180) < 16:
            continue                                         # the arrow sits there
        major = i % 2 == 0
        x, y = pol(cx, cy, rim - (62 if major else 54), b)
        a.text(x, y, lab, 44 if major else 28, pal.fg if lab == "N" else pal.label if major else pal.dim, "mm", major)
    if bearing is not None:                                  # arrowhead on the rim at the FROM bearing, pointing inward
        tip, bl, br = pol(cx, cy, rim - 64, bearing), pol(cx, cy, rim + 22, bearing - 9), pol(cx, cy, rim + 22, bearing + 9)
        a.poly([tip, bl, pol(cx, cy, rim + 4, bearing), br], col, outline=mix(col, (0, 0, 0), 0.4), width=2)
    # the centre: direction, speed, unit
    unit = str(d.get("unit") or "")
    if v is None:
        a.text(cx, cy + 60, "---", 120, pal.dim, "ms")
    else:
        word = "CALM" if d.get("calm") else "VRB" if d.get("vrb") else f"{d.get('point', '')} {round(bearing or 0) % 360:03d}°"
        a.text(cx, cy - 96, word.strip(), 38, col, "ms", True)
        sz = a.fit(num_text(v, 0 if v >= 10 else 1), 150, 250)
        a.text(cx, cy + 48, num_text(v, 0 if v >= 10 else 1), sz, pal.fg, "ms")
        a.text(cx, cy + 96, unit, 36, pal.label, "ms")
        if g is not None or lo is not None:
            a.text(cx, cy + R + 8, f"gust {num_text(g)}  lull {num_text(lo)}", 34, pal.soft, "ms")
    return a.done()


# ---- thermometer -------------------------------------------------------------------------------------------------


def thermometer(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """A glass tube in the temperature colour on a fixed scale, feels-like and high/low marks, the large number.
    ``d``: ``temp feels high low dew`` (display unit), ``unit`` (``C``/``F``), ``lo``/``hi`` (scale ends), ``fahr``."""
    tall = h > 1.25 * w
    a = Art(w, h, pal.bg, (400, 560) if tall else (480, 320))
    fah = bool(d.get("fahr"))
    t = d.get("temp")
    to_c = (lambda x: (x - 32) * 5 / 9) if fah else (lambda x: x)
    tmin, tmax = float(d["lo"]), float(d["hi"])
    tc = temp_colour(to_c(t)) if t is not None else pal.dim
    top, bot, tx = (70.0, 400.0, 62.0) if tall else (36.0, 224.0, 56.0)
    br = 38.0 if tall else 28.0

    def ty(x: float) -> float:
        return bot - (min(max(x, tmin), tmax) - tmin) / (tmax - tmin) * (bot - top)

    tw_ = 26.0 if tall else 20.0
    a.rect(tx - tw_ / 2, top - tw_ / 2, tw_, bot - top + tw_, pal.track, r=tw_ / 2)
    a.circle(tx, bot + br * 0.7, br, fill=pal.track)
    step = 10 if (tmax - tmin) <= 70 else 20
    v = math.ceil(tmin / step) * step
    while v <= tmax:                                         # scale ticks and numbers
        a.line([(tx + tw_ / 2 + 6, ty(v)), (tx + tw_ / 2 + 16, ty(v))], pal.dim, 2.5, cap=False)
        a.text(tx + tw_ / 2 + 22, ty(v) + 7, f"{v:g}", 20, pal.dim)
        v += step
    if t is not None:
        a.rect(tx - tw_ / 2 + 6, ty(t), tw_ - 12, bot - ty(t) + br * 0.7, tc, r=(tw_ - 12) / 2)
    a.circle(tx, bot + br * 0.7, br - 7, fill=tc)
    f = d.get("feels")
    if f is not None:                                         # feels-like: a hollow marker on the left of the tube
        y = ty(f)
        a.poly([(tx - tw_ / 2 - 3, y), (tx - tw_ / 2 - 18, y - 9), (tx - tw_ / 2 - 18, y + 9)], None, FEELS, 3)
    for val, c in ((d.get("high"), HOT), (d.get("low"), COLD)):
        if val is not None:
            y = ty(val)
            a.poly([(tx - tw_ / 2 - 3, y), (tx - tw_ / 2 - 15, y - 8), (tx - tw_ / 2 - 15, y + 8)], c)
    hx = 150.0 if tall else 150.0
    unit = "°" + str(d.get("unit") or "")
    txt = num_text(t, 1)
    size = a.fit(txt, 112, (400 if tall else 480) - hx - 80)
    by = 190.0 if tall else 120.0
    nw = a.text(hx, by, txt, size, pal.fg if t is not None else pal.dim)
    if t is not None:
        a.text(hx + nw + 6, by - size * 0.38, unit, size * 0.42, tc, "ls")
    y = by + 56
    if f is not None:
        a.text(hx, y, "feels", 26, pal.label)
        a.text(hx + 90, y, f"{num_text(f, 1)}°", 34, FEELS)
        y += 58
    hi_, lo_ = d.get("high"), d.get("low")
    if tall:
        for lab, val, c in (("high", hi_, HOT), ("low", lo_, COLD)):
            if val is not None:
                a.text(hx, y, lab, 26, pal.label)
                a.text(hx + 90, y, f"{num_text(val, 1)}°", 38, c)
                y += 62
        if d.get("dew") is not None:
            a.text(hx, y, "dew", 26, pal.label)
            a.text(hx + 90, y, f"{num_text(d['dew'], 1)}°", 34, pal.soft)
    else:
        x = hx
        for lab, val, c in (("high", hi_, HOT), ("low", lo_, COLD)):
            if val is not None:
                a.text(x, y, lab, 24, pal.label)
                a.text(x + 66, y, f"{num_text(val, 0)}°", 36, c)
                x += 170
        if d.get("dew") is not None:
            a.text(hx, y + 52, "dew point", 24, pal.label)
            a.text(hx + 150, y + 52, f"{num_text(d['dew'], 1)}°", 30, pal.soft)
    return a.done()


# ---- windsock ----------------------------------------------------------------------------------------------------


def _ring(a: Art, centre: tuple[float, float], r: float, axis_deg: float, inner: RGB, rim: RGB | None,
          squash: float = 0.38) -> None:
    cx, cy = centre
    ang = math.radians(axis_deg)
    pts = []
    for i in range(40):
        t = 2 * math.pi * i / 40
        u, v = r * squash * math.cos(t), r * math.sin(t)
        pts.append((cx + u * math.cos(ang) - v * math.sin(ang), cy + u * math.sin(ang) + v * math.cos(ang)))
    a.poly(pts, inner, rim, 2.5 if rim else 1)


def windsock(w: int, h: int, d: Mapping[str, Any], pal: Pal, now: float = 0.0) -> Image.Image:
    """Five stripes in aviation orange and white on a pole above a ground ellipse with the points of the compass:
    fully out at 15 kt (``d['kt']``), drooping by speed (``90 * min(1, v/15)^0.7``), each stripe about 3 kt, heading
    downwind seen obliquely, a gentle sway (``d['sway']`` degrees, moving with ``now``) and a flutter of the tail."""
    a = Art(w, h, pal.bg, (480, 300), ss=2)
    kt, from_deg = d.get("kt"), d.get("dir")
    px, ground, top = 200.0, 196.0, 40.0
    a.ellipse(px, ground, 76, 18, fill=pal.face, outline=pal.dim, width=1.5)
    for lab, gx, gy in (("N", 0, -17), ("S", 0, 17), ("E", 76, 0), ("W", -76, 0)):
        a.text(px + gx * 1.22, ground + gy * 1.5 + 5, lab, 17, pal.dim, "mm", True)
    a.line([(px, ground), (px, top - 8)], pal.label, 6)
    a.circle(px, top - 12, 7, fill=pal.fg)
    unit, spd = str(d.get("unit") or ""), d.get("speed")
    if kt is None or from_deg is None:
        a.text(px + 160, 150, "---" if kt is None else "calm", 40, pal.dim, "mm")
        return _sock_caption(a, d, pal)
    e = min(1.0, kt / 15.0)
    sway = float(d.get("sway") or 0.0)
    swing = sway * math.sin(2 * math.pi * 0.8 * now)
    theta = math.radians(90 * e ** 0.7)
    hd = math.radians((from_deg + 180 + swing) % 360)
    hx, hz = math.sin(hd), math.cos(hd)
    k, L = 0.38, 206.0
    sh = min(L * math.sin(theta) * 0.75, 150)
    a.line([(px, ground), (px + hx * sh * 0.9, ground - hz * sh * k * 0.9)], mix(pal.bg, (0, 0, 0), 0.5), 9)
    lit = min(5, int(kt / 3 + 1e-9))
    nodes = [(px + (6 if hx >= 0 else -6), top + 4)]
    dirs = []
    for i in range(5):
        t_i = theta if i < lit else max(0.0, theta - math.radians(14 * (i - lit + 1)))
        if i >= 3 and kt >= 1:
            t_i += math.radians(2.5 * (1 + sway / 4) * math.sin(now * 9.0 + i * 1.7))      # tail flutter
        dx, dy = hx * math.sin(t_i), -hz * k * math.sin(t_i) + math.cos(t_i)
        seg = L / 5 * (1.0 if i < lit or e >= 1 else 0.92)
        x0, y0 = nodes[-1]
        nodes.append((x0 + dx * seg, y0 + dy * seg))
        dirs.append((dx, dy))
    radii = [24 - 11 * i / 5 for i in range(6)]
    norms = []
    for i in range(6):
        tx, ty = dirs[0] if i == 0 else dirs[4] if i == 5 else (dirs[i - 1][0] + dirs[i][0], dirs[i - 1][1] + dirs[i][1])
        n = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / n, tx / n
        if ny > 0 or (abs(ny) < 1e-6 and nx < 0):
            nx, ny = -nx, -ny
        norms.append((nx, ny))
    away = hz > 0.05
    ang = math.degrees(math.atan2(dirs[0][1], dirs[0][0]))
    if not away:
        _ring(a, nodes[0], radii[0], ang, (70, 30, 6), (172, 178, 190))
    for i in range(5):
        base = SOCK_A if i % 2 == 0 else SOCK_B
        if i >= lit and e < 1:
            base = mix(base, pal.bg, 0.2)
        tones = [mix(base, (255, 255, 255), 0.18), base, mix(base, (0, 0, 0), 0.30)]
        (ax, ay), (bx, by), (n0x, n0y), (n1x, n1y) = nodes[i], nodes[i + 1], norms[i], norms[i + 1]
        r0, r1 = radii[i], radii[i + 1]
        for tone, (u0, u1) in zip(tones, [(1.0, 0.45), (0.45, -0.35), (-0.35, -1.0)]):
            a.poly([(ax + n0x * r0 * u0, ay + n0y * r0 * u0), (bx + n1x * r1 * u0, by + n1y * r1 * u0),
                    (bx + n1x * r1 * u1, by + n1y * r1 * u1), (ax + n0x * r0 * u1, ay + n0y * r0 * u1)], tone)
    _ring(a, nodes[5], radii[5], math.degrees(math.atan2(dirs[4][1], dirs[4][0])), (120, 48, 8), None, 0.32)
    if away:
        _ring(a, nodes[0], radii[0], ang, (70, 30, 6), (172, 178, 190))
    a.line([(px, top - 2), nodes[0]], pal.label, 3.5)
    return _sock_caption(a, d, pal)


def _sock_caption(a: Art, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    spd, unit = d.get("speed"), str(d.get("unit") or "")
    if spd is not None:
        word = "calm" if d.get("calm") else f"{d.get('point', '')} → {d.get('to', '')}"
        a.text(240, 276, f"{num_text(spd, 0)} {unit}", 34, pal.fg, "rs", True)
        a.text(252, 276, word.strip(), 30, pal.label, "ls")
    return a.done()


# ---- dials: barometer and humidity -------------------------------------------------------------------------------


def _dial(a: Art, cx: float, cy: float, R: float, lo: float, hi: float, pal: Pal, ticks: Sequence[float],
          major: Sequence[float]) -> "callable":
    b0, span = 225.0, 270.0

    def pb(x: float) -> float:
        return b0 + (min(max(x, lo), hi) - lo) / (hi - lo) * span

    a.arc(cx, cy, R, pb(lo), pb(hi), 16, pal.track, caps=True)
    for v in ticks:
        n = 20 if v in major else 14
        a.line([pol(cx, cy, R - 14, pb(v)), pol(cx, cy, R - 14 - n, pb(v))], pal.dim, 2.5, cap=False)
    return pb


def barometer(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """An aneroid dial: the pressure, a ghost marker at the value of 3 h ago, the arc between them in the tendency
    colour, the trend word. ``d``: ``p``, ``p3`` (3 h ago or None), ``unit``, ``lo``/``hi`` (the dial), ``digits``,
    ``word``, ``delta`` (change, display unit), ``dcol`` (``rise|steady|fall|fast``), ``hpa_delta``."""
    a = Art(w, h, pal.bg, (400, 480))
    cx, cy, R = 200.0, 205.0, 142.0
    lo, hi = float(d["lo"]), float(d["hi"])
    ticks = [lo + (hi - lo) * i / 10 for i in range(11)]
    pb = _dial(a, cx, cy, R, lo, hi, pal, ticks, [ticks[0], ticks[5], ticks[10]])
    p, p3 = d.get("p"), d.get("p3")
    dig = int(d.get("digits", 1))
    tcol = {"rise": GOOD, "fall": WARN, "fast": CRIT}.get(str(d.get("dcol")), pal.soft)
    for frac, word in ((0.12, "Stormy"), (0.33, "Rain"), (0.55, "Change"), (0.76, "Fair"), (0.93, "Dry")):
        x, y = pol(cx, cy, R + 34, pb(lo + (hi - lo) * frac))
        half = a.tw(word, 17) / 2 + 2                  # kept inside the reference width (Stormy would be cut off)
        a.text(max(half - a.ox / a.k, min(400 + a.ox / a.k - half, x)), y + 5, word, 17, pal.dim, "ms")
    if p is not None and p3 is not None:
        a.arc(cx, cy, R, *sorted((pb(p3), pb(p))), 16, tcol, caps=True)
        gb = pb(p3)
        a.poly([pol(cx, cy, R - 12, gb), pol(cx, cy, R - 34, gb - 4.5), pol(cx, cy, R - 34, gb + 4.5)], pal.face, pal.label, 2)
    if p is not None:
        nb = pb(p)
        a.poly([pol(cx, cy, R - 4, nb), pol(cx, cy, R + 26, nb - 6), pol(cx, cy, R + 26, nb + 6)], pal.fg)
    for v in (lo, hi):
        x, y = pol(cx, cy, R, pb(v))
        a.text(x, y + 30, f"{v:g}", 18, pal.dim, "ms")
    txt = num_text(p, dig)
    a.text(cx, cy + 22, txt, a.fit(txt, 76, 190), pal.fg if p is not None else pal.dim, "ms")
    a.text(cx, cy + 56, str(d.get("unit") or ""), 24, pal.label, "ms")
    word = d.get("word")
    if word:
        a.text(cx + (12 if d.get("dcol") != "steady" else 0), cy + 178, str(word), 28, tcol, "ms", True)
        if d.get("dcol") != "steady":
            tri(a, cx - a.tw(str(word), 28, True) / 2 - 2, cy + 168, 18, d.get("dcol") == "rise", tcol)
    if d.get("delta") is not None:
        s = d["delta"]
        a.text(cx, cy + 214, f"{'+' if s >= 0 else '−'}{abs(s):.{dig}f} {d.get('unit', '')} in 3 h", 22, pal.label, "ms")
    return a.done()


def humidity(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """The same dial for 0-100 %: a comfort band 30-60 shaded, the value large, the dew point with its comfort word.
    ``d``: ``rh``, ``dew`` (display unit), ``unit``, ``word``, ``wcol`` (``good|warn|crit|cold``)."""
    a = Art(w, h, pal.bg, (360, 480))
    cx, cy, R = 180.0, 190.0, 130.0
    pb = _dial(a, cx, cy, R, 0, 100, pal, list(range(0, 101, 10)), [0, 50, 100])
    a.arc(cx, cy, R, pb(30), pb(60), 16, mix(GOOD, pal.bg, 0.55))
    rh = d.get("rh")
    if rh is not None:
        a.arc(cx, cy, R, pb(0), pb(rh), 16, HUMID, caps=True)
        x, y = pol(cx, cy, R, pb(rh))
        a.circle(x, y, 13, fill=pal.fg)
    txt = num_text(rh, 0)
    nw = a.text(cx - 14, cy + 38, txt, a.fit(txt, 92, 150), pal.fg if rh is not None else pal.dim, "ms")
    a.text(cx + nw / 2 - 4, cy + 38, "%" if rh is not None else "", 34, HUMID, "ls")
    for v in (0, 100):
        x, y = pol(cx, cy, R, pb(v))
        a.text(x, y + 36, str(v), 18, pal.dim, "ms")
    a.text(cx, cy + 66, "comfort 30-60", 16, mix(GOOD, pal.label, 0.4), "ms")
    dew = d.get("dew")
    a.text(30, cy + 196, "dew point", 22, pal.label)
    if dew is not None:
        a.text(330, cy + 198, f"{dew:.1f}°{d.get('unit', '')}", 36, pal.fg, "rs")
        word, wcol = str(d.get("word") or ""), {"good": GOOD, "warn": WARN, "crit": CRIT, "cold": COLD}.get(str(d.get("wcol")), pal.soft)
        if word:
            tw_ = a.tw(word, 28, True)
            a.rect(330 - tw_ - 20, cy + 218, tw_ + 20, 40, wcol, r=8)
            a.text(330 - 10, cy + 247, word, 28, (14, 18, 26), "rs", True)
    return a.done()


# ---- rain gauge --------------------------------------------------------------------------------------------------


def rain_gauge(w: int, h: int, d: Mapping[str, Any], pal: Pal, now: float = 0.0) -> Image.Image:
    """A graduated tube filling with today's rain, the rate with its band word and colour, hourly bars at the bottom,
    drops falling over the tube while it rains (``d['drops']`` = how many, 0 = none; moves with ``now``).
    ``d``: ``today rate`` (display unit), ``unit``, ``full`` (tube scale), ``band`` (word), ``mm_rate``, ``hours`` (list)."""
    a = Art(w, h, pal.bg, (360, 480), ss=2 if d.get("drops") else 3)
    tx, top, bot, tw_ = 34.0, 36.0, 330.0, 76.0
    full = float(d.get("full") or 1.0)
    today, rate = d.get("today"), d.get("rate")
    a.rect(tx, top, tw_, bot - top, pal.face, r=14, outline=pal.dim, width=3)
    fh = 0.0
    if today:
        fh = (bot - top - 8) * min(today, full) / full
        a.rect(tx + 6, bot - 4 - fh, tw_ - 12, fh, RAIN, r=8)
        a.rect(tx + 6, bot - 4 - fh, tw_ - 12, min(6.0, fh), mix(RAIN, (255, 255, 255), 0.35), r=3)
    for i in range(1, 5):
        y = bot - 4 - (bot - top - 8) * i / 5
        a.line([(tx + tw_ - 18, y), (tx + tw_ - 5, y)], pal.dim, 2.5, cap=False)
    a.text(tx + tw_ + 8, top + 18, f"{full:g}", 20, pal.dim)
    n = int(d.get("drops") or 0)
    span = max(20.0, bot - top - fh - 30)
    for i in range(n):                                          # drops: each falls at its own phase, wraps over the water
        ph = (now * 1.1 + i * 0.37 + (i * i % 5) * 0.11) % 1.0
        x = tx + 14 + (i * 41) % int(tw_ - 28)
        y = top + 6 + ph * span
        a.line([(x + 4, y), (x, y + 15)], mix(RAIN, (255, 255, 255), 0.45), 3)
    nx = 150.0
    unit = str(d.get("unit") or "")
    fine = 2 if unit.lower().startswith("in") else 1              # a tenth of an inch is too coarse
    txt = num_text(today, fine if (today or 0) < 100 else 0)
    size = a.fit(txt, 88, 190)
    a.text(nx, 120, txt, size, pal.fg if today is not None else pal.dim)
    a.text(nx, 160, f"{unit} today", 30, pal.label)
    band, bcol = str(d.get("band") or ""), d.get("bcol") or pal.soft
    a.text(nx, 226, "rate", 24, pal.label)
    a.text(nx + 66, 232, num_text(rate, fine), 48, pal.fg if rate is not None else pal.dim)
    a.text(nx + 66, 268, f"{unit}/h", 24, pal.label)
    if band and rate is not None:
        tw_b = a.tw(band, 26, True)
        a.rect(nx, 284, tw_b + 22, 38, bcol, r=8)
        a.text(nx + 11, 312, band, 26, (14, 18, 26), "ls", True)
    hours = d.get("hours") or []
    if hours:
        bx, bw, base, bh = 30.0, 300.0, 458.0, 80.0
        step = bw / len(hours)
        mx = max(max(hours), float(d.get("hour_min") or 0.0), 1e-9)
        a.text(bx, base - bh - 8, "last hours", 22, pal.label)
        for i, v in enumerate(hours):
            hh = max(3.0, bh * v / mx) if v > 0 else 3.0
            c = rain_band(v * float(d.get("to_mm") or 1.0))[1] if v > 0 else pal.track
            a.rect(bx + i * step + 1.5, base - hh, max(1.0, step - 3), hh, c, r=1.5)
    return a.done()


# ---- UV meter ----------------------------------------------------------------------------------------------------


def uv_meter(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """The index as a large whole number on a chip in the WHO colour, the risk word, 11 segments (0-10, 11+) with the
    current one lit, solar radiation under it. ``d``: ``uv``, ``solar``."""
    a = Art(w, h, pal.bg, (360, 300))
    uv = d.get("uv")
    col, word = uv_band(uv) if uv is not None else (pal.dim, "")
    seg = 11
    sw = 360 / seg
    cur = min(seg - 1, int(uv)) if uv is not None else -1
    for i in range(seg):
        c = uv_band(i)[0]
        hh = 18 + i * 5
        a.rect(i * sw + 2, 120 - hh, sw - 4, hh, c if i <= cur else mix(c, pal.bg, 0.78), r=3)
    a.rect(10, 138, 126, 118, col, r=16)
    txt = num_text(None if uv is None else float(round(uv)), 0)
    a.text(73, 236, txt, a.fit(txt, 120, 110, True), (14, 18, 26), "ms", True)
    if word:
        a.text(156, 205, word, a.fit(word, 46, 195, True), col, "ls", True)
        a.text(156, 240, "UV index", 24, pal.label)
    if d.get("solar") is not None:
        a.text(350, 285, f"{d['solar']:.0f} W/m²", 26, pal.soft, "rs")
    return a.done()


# ---- anemometer --------------------------------------------------------------------------------------------------


def anemometer(w: int, h: int, d: Mapping[str, Any], pal: Pal, phase: float = 0.0) -> Image.Image:
    """Three cups at 120 degrees on a hub, seen from above, rotated by ``phase`` degrees (the widget integrates it so
    the rotor never jumps), a translucent blur disc from Beaufort 8, force and name with the speed beside it.
    ``d``: ``speed`` (display unit), ``unit``, ``bft``, ``name``, ``blur``."""
    a = Art(w, h, pal.bg, (480, 300), ss=2)
    cx, cy, R = 120.0, 150.0, 108.0
    bft = int(d.get("bft") or 0)
    col = BFT_COL[bft] if d.get("speed") is not None else pal.dim
    a.circle(cx, cy, R + 12, fill=pal.face, outline=pal.track, width=2)
    if d.get("blur"):
        a.circle(cx, cy, R, fill=mix(col, pal.bg, 0.8))
    for i in range(3):
        ang = phase + i * 120
        ex, ey = pol(cx, cy, R * 0.74, ang)
        a.line([(cx, cy), (ex, ey)], pal.label, 6)
        # the cup: a half disc open towards the direction of travel, seen from above
        tx, ty = math.cos(math.radians(ang)), math.sin(math.radians(ang))   # tangent (clockwise) in picture coords
        pts = []
        for j in range(13):
            t = math.pi * j / 12
            u, v = 26 * math.cos(t), 26 * math.sin(t)
            # u along the tangent, v along the outward radius
            rx, ry = math.sin(math.radians(ang)), -math.cos(math.radians(ang))
            pts.append((ex + u * tx * -1 + v * rx * 0.6, ey + u * ty * -1 + v * ry * 0.6))
        a.poly(pts, col if i else mix(col, (255, 255, 255), 0.25), mix(col, (0, 0, 0), 0.4), 1.5)
    a.circle(cx, cy, 14, fill=pal.fg)
    spd, unit = d.get("speed"), str(d.get("unit") or "")
    a.text(250, 112, "Bft", 26, pal.label)
    txt = str(bft) if d.get("speed") is not None else "-"
    a.text(300, 118, txt, 78, col, "ls", True)
    name = str(d.get("name") or "")
    if name:
        a.text(250, 170, name, a.fit(name, 36, 220, True), pal.fg, "ls", True)
    if spd is not None:
        a.text(250, 232, f"{num_text(spd, 0 if spd >= 10 else 1)} {unit}", 44, pal.soft)
    return a.done()
