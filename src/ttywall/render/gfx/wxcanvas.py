"""Drawing kit of the weather scene (#599): the canvas, the palette, the icons and the instruments the full-screen
weather pages share (``wxdash.py`` = style dashboard, ``wxpro.py`` = style pro). Ported from the approved design mockups
(``docs/design/weather-mockup*.py``). Pure functions of their arguments, Pillow only, no I/O.

Everything is drawn in a reference frame of 1920 x 1080 units. ``Canvas`` maps a unit to ``K`` pixels (3x supersampling
times the picture's scale), draws flat fills only and reduces with LANCZOS: anti-aliasing without gradients, so the
picture survives RGB565 on a framebuffer. A canvas can cover a part of the frame (``origin``/``size``, RGBA: the moving
windsock is drawn alone and laid over the cached picture)."""
from __future__ import annotations

import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from ttywall.render.gfx.scene import FONT_DIR

REF_W, REF_H, SS = 1920, 1080, 3
W, H = REF_W, REF_H

# ---------------------------------------------------------------- palette
BG = (10, 13, 19)
CARD = (19, 24, 33)
CARD_EDGE = (29, 35, 47)
TRACK = (35, 42, 56)
GRID = (32, 39, 52)
LABEL = (124, 135, 154)
DIM = (88, 98, 116)
TXT = (234, 237, 243)
SOFT = (188, 195, 208)

HOT = (255, 118, 96)      # today's high
COLD = (96, 196, 255)     # today's low
FEELS = (255, 186, 82)    # feels-like
PRESS = (176, 148, 255)   # pressure accent
HUMID = (72, 206, 190)    # humidity accent
RAIN = (82, 156, 255)     # rain accent
SUN = (255, 196, 72)
MOON = (214, 220, 234)
BOLT = (255, 224, 70)
GOOD = (96, 214, 128)
WARN = (255, 176, 60)
CRIT = (255, 84, 72)
LIVE = (88, 222, 120)

TEMP_STOPS = [(-10, (123, 92, 214)), (0, (47, 125, 225)), (10, (63, 181, 165)), (20, (242, 194, 48)),
              (30, (240, 123, 31)), (38, (215, 38, 43))]
BFT_KMH = [1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118]   # lower bound of force 1..12
BFT_COL = [(140, 150, 166), (130, 206, 240), (96, 196, 232), (78, 204, 178), (112, 212, 110), (176, 222, 72),
           (236, 220, 60), (250, 180, 50), (250, 132, 44), (240, 82, 44), (222, 44, 64), (200, 44, 124), (170, 54, 196)]
BFT_NAME = ["Calm", "Light air", "Light breeze", "Gentle breeze", "Moderate breeze", "Fresh breeze", "Strong breeze",
            "Near gale", "Gale", "Strong gale", "Storm", "Violent storm", "Hurricane force"]
UV_COL = [(0, (78, 190, 90)), (3, (246, 216, 50)), (6, (245, 140, 34)), (8, (232, 60, 46)), (11, (172, 100, 222))]
UV_WORD = [(0, "Low"), (3, "Moderate"), (6, "High"), (8, "Very high"), (11, "Extreme")]
RAIN_BANDS = [(0.0, "Dry", (110, 122, 140)), (0.01, "Light", (142, 203, 255)), (2.6, "Moderate", (47, 125, 225)),
              (7.7, "Heavy", (242, 194, 48)), (50.0, "Violent", (192, 60, 207))]
POINTS16 = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def mix(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def scale_col(stops, v):
    if v <= stops[0][0]:
        return stops[0][1]
    for (v0, c0), (v1, c1) in zip(stops, stops[1:]):
        if v <= v1:
            return mix(c0, c1, (v - v0) / (v1 - v0))
    return stops[-1][1]


def temp_col(t):
    return scale_col(TEMP_STOPS, t)


def bft(kmh):
    f = 0
    for i, lo in enumerate(BFT_KMH):
        if kmh >= lo:
            f = i + 1
    return f


def uv_band(u):
    c = w = None
    for lo, col in UV_COL:
        if u >= lo:
            c = col
    for lo, word in UV_WORD:
        if u >= lo:
            w = word
    return c, w


def rain_band(rate):
    out = RAIN_BANDS[0]
    for b in RAIN_BANDS:
        if rate >= b[0]:
            out = b
    return out


# ---------------------------------------------------------------- canvas (coordinates in reference units)
@lru_cache(maxsize=256)
def _ft(name: str, px: int):
    return ImageFont.truetype(str(FONT_DIR / name), px)


class C:
    def __init__(self, scale: float = 1.0, origin=(0.0, 0.0), size=(REF_W, REF_H), bg=BG, alpha=False):
        self.K = SS * scale
        self.ox, self.oy = origin
        self.size = size
        self.alpha = alpha
        px = (max(1, round(size[0] * self.K)), max(1, round(size[1] * self.K)))
        self.img = Image.new("RGBA", px, (0, 0, 0, 0)) if alpha else Image.new("RGB", px, bg)
        self.d = ImageDraw.Draw(self.img)

    def F(self, size, bold=False):
        return _ft("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", max(1, round(size * self.K)))

    def MF(self, size, bold=False):
        return _ft("DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf", max(1, round(size * self.K)))

    def p(self, v):
        return round(v * self.K)

    def pt(self, x, y):
        return (round((x - self.ox) * self.K), round((y - self.oy) * self.K))

    def rect(self, x, y, w, h, fill, r=0, outline=None, width=1):
        x0, y0 = self.pt(x, y)
        box = [x0, y0, x0 + self.p(w) - 1, y0 + self.p(h) - 1]
        if box[2] < box[0] or box[3] < box[1]:
            return
        self.d.rounded_rectangle(box, radius=self.p(r), fill=fill, outline=outline, width=self.p(width) if outline else 0)

    def circle(self, cx, cy, r, fill=None, outline=None, width=1):
        self.ellipse(cx, cy, r, r, fill, outline, width)

    def ellipse(self, cx, cy, rx, ry, fill=None, outline=None, width=1):
        a, b = self.pt(cx - rx, cy - ry)
        c_, d_ = self.pt(cx + rx, cy + ry)
        self.d.ellipse([a, b, c_, d_], fill=fill, outline=outline, width=self.p(width) if outline else 0)

    def poly(self, pts, fill, outline=None, width=1):
        self.d.polygon([self.pt(x, y) for x, y in pts], fill=fill, outline=outline,
                       width=self.p(width) if outline else 0)

    def line(self, pts, fill, width=1, round_cap=True):
        q = [self.pt(x, y) for x, y in pts]
        self.d.line(q, fill=fill, width=max(1, self.p(width)), joint="curve")
        if round_cap and width >= 2:
            for x, y in (pts[0], pts[-1]):
                self.circle(x, y, width / 2, fill=fill)

    def arc(self, cx, cy, r, b0, b1, width, fill, caps=False):
        """Arc along compass bearings b0 -> b1 (clockwise, 0 = up), centreline radius r."""
        R = r + width / 2
        if b1 - b0 <= 0.01:
            return
        a, b = self.pt(cx - R, cy - R)
        c_, d_ = self.pt(cx + R, cy + R)
        self.d.arc([a, b, c_, d_], b0 - 90, b1 - 90, fill=fill, width=max(1, self.p(width)))
        if caps:
            for bb in (b0, b1):
                x, y = pol(cx, cy, r, bb)
                self.circle(x, y, width / 2, fill=fill)

    def pieslice(self, cx, cy, r, a0, a1, fill):
        a, b = self.pt(cx - r, cy - r)
        c_, d_ = self.pt(cx + r, cy + r)
        self.d.pieslice([a, b, c_, d_], a0, a1, fill=fill)

    def text(self, x, y, s, size, fill, anchor="ls", bold=False):
        self.d.text(self.pt(x, y), s, font=self.F(size, bold), fill=fill, anchor=anchor)
        return self.tw(s, size, bold)

    def tw(self, s, size, bold=False):
        return self.F(size, bold).getlength(s) / self.K

    def fit(self, s, size, width, bold=False):
        """``size``, or the smaller one at which ``s`` is ``width`` wide."""
        return min(size, size * width / max(1e-6, self.tw(s, size, bold)))

    def mono(self, x, y, s, size, fill, anchor="ls", bold=False):
        self.d.text(self.pt(x, y), s, font=self.MF(size, bold), fill=fill, anchor=anchor)
        return self.MF(size, bold).getlength(s) / self.K

    def mono_width(self, s, size, bold=False):
        return self.MF(size, bold).getlength(s) / self.K

    def halo_text(self, x, y, s, size, fill, halo, anchor="ls"):
        self.d.text(self.pt(x, y), s, font=self.F(size), fill=fill, anchor=anchor, stroke_width=self.p(4), stroke_fill=halo)
        return self.tw(s, size)

    def clock_left(self, clock, weekday, date, size=56, small=19, gap=20):
        """The left edge of ``clock_block``: nothing else of that line may pass it."""
        return 1888 - self.tw(clock, size) - gap - max(self.tw(weekday, small), self.tw(date, small))

    def clock_block(self, clock, weekday, date, base, weekday_y, date_y, size=56, small=19, gap=20):
        """The right end of a page header: the clock (with AM/PM in 12 h, ``pagekit.clock_label``) on ``base``, the
        weekday and the date left of it. Returns the left edge of the block (``clock_left``)."""
        self.text(1888, base, clock, size, TXT, anchor="rs")
        x = 1888 - self.tw(clock, size) - gap
        self.text(x, weekday_y, weekday, small, SOFT, anchor="rs")
        self.text(x, date_y, date, small, LABEL, anchor="rs")
        return self.clock_left(clock, weekday, date, size, small, gap)

    def caps(self, x, y, s, size=17, fill=LABEL, track=0.14, anchor="l", bold=True):
        """Small uppercase label with letter spacing; y is the baseline. anchor l|r|m."""
        s = s.upper()
        widths = [self.tw(ch, size, bold) for ch in s]
        total = sum(widths) + track * size * (len(s) - 1)
        if anchor == "r":
            x -= total
        elif anchor == "m":
            x -= total / 2
        for ch, w in zip(s, widths):
            self.text(x, y, ch, size, fill, bold=bold)
            x += w + track * size
        return total

    def value(self, x, y, num, unit, size, fill=TXT, ufill=LABEL, usize=None, anchor="l", gap=None):
        """Number + small unit on one baseline. anchor l|r|m refers to the whole group."""
        usize = usize or max(16, round(size * 0.34))
        gap = size * 0.08 if gap is None else gap
        wn, wu = self.tw(num, size), (self.tw(unit, usize) if unit else 0)
        total = wn + (gap + wu if unit else 0)
        if anchor == "r":
            x -= total
        elif anchor == "m":
            x -= total / 2
        self.text(x, y, num, size, fill)
        if unit:
            self.text(x + wn + gap, y, unit, usize, ufill)
        return total

    def card(self, x, y, w, h, label, dot, note=None, edge=None):
        self.rect(x, y, w, h, CARD, r=18, outline=edge or CARD_EDGE, width=1.5 if edge else 1)
        self.circle(x + 30, y + 32, 5, fill=dot)
        self.caps(x + 44, y + 38, label)
        if note:
            self.caps(x + w - 26, y + 38, note, fill=DIM, anchor="r", bold=False, size=15)

    def done(self, width, height):
        """The picture at ``width`` x ``height`` pixels (RGB; an RGBA canvas stays RGBA, premultiplied for the reduction)."""
        if self.alpha:
            return self.img.convert("RGBa").resize((width, height), Image.LANCZOS).convert("RGBA")
        return self.img.resize((width, height), Image.LANCZOS)


def pol(cx, cy, r, b):
    a = math.radians(b)
    return cx + r * math.sin(a), cy - r * math.cos(a)



# ---------------------------------------------------------------- icons (shapes only)
def icon_sun(c, cx, cy, s, rays=True, col=SUN):
    r = s * 0.2
    if rays:
        for i in range(8):
            b = i * 45
            c.line([pol(cx, cy, r * 1.45, b), pol(cx, cy, r * 1.95, b)], col, width=max(2, s * 0.055))
    c.circle(cx, cy, r, fill=col)


def icon_crescent(c, cx, cy, r, col=MOON):
    """A crescent moon of radius ``r`` (a weather symbol; ``moon`` below draws the real phase)."""
    cut, away, th = r * 0.85, r * 0.7, -math.pi / 4          # the circle that is taken out, up and to the right
    a = math.acos((r * r + away * away - cut * cut) / (2 * r * away))
    b = math.acos((cut * cut + away * away - r * r) / (2 * cut * away))
    ox, oy = cx + away * math.cos(th), cy + away * math.sin(th)
    steps = [i / 40 for i in range(41)]
    outer = [th + a + (2 * math.pi - 2 * a) * k for k in steps]
    inner = [th + math.pi + b - 2 * b * k for k in steps]
    c.poly([(cx + r * math.cos(v), cy + r * math.sin(v)) for v in outer]
           + [(ox + cut * math.cos(v), oy + cut * math.sin(v)) for v in inner], col)


def _cloud_shapes(cx, cy, s, grow=0.0):
    g = grow
    return [("c", cx - s * 0.2, cy + s * 0.06, s * 0.17 + g), ("c", cx + 0.01 * s, cy - s * 0.06, s * 0.23 + g),
            ("c", cx + s * 0.22, cy + s * 0.07, s * 0.16 + g),
            ("r", cx - s * 0.37 - g, cy + s * 0.06 - g, s * 0.75 + 2 * g, s * 0.17 + 2 * g, s * 0.085 + g)]


def icon_cloud(c, cx, cy, s, col=(206, 214, 228), bg=CARD, ring=0.05):
    for shp in _cloud_shapes(cx, cy, s, s * ring):
        if shp[0] == "c":
            c.circle(shp[1], shp[2], shp[3], fill=bg)
        else:
            c.rect(shp[1], shp[2], shp[3], shp[4], bg, r=shp[5])
    for shp in _cloud_shapes(cx, cy, s):
        if shp[0] == "c":
            c.circle(shp[1], shp[2], shp[3], fill=col)
        else:
            c.rect(shp[1], shp[2], shp[3], shp[4], col, r=shp[5])


def icon(c, kind, cx, cy, s, bg=CARD):
    if kind == "sun":
        icon_sun(c, cx, cy, s * 1.05)
    elif kind == "partly":
        icon_sun(c, cx - s * 0.16, cy - s * 0.14, s * 0.82)
        icon_cloud(c, cx + s * 0.06, cy + s * 0.1, s * 0.85, bg=bg)
    elif kind == "moon":
        icon_crescent(c, cx, cy, s * 0.36)
    elif kind == "partly_night":
        icon_crescent(c, cx - s * 0.18, cy - s * 0.16, s * 0.27)
        icon_cloud(c, cx + s * 0.06, cy + s * 0.1, s * 0.85, bg=bg)
    elif kind == "cloudy":
        icon_cloud(c, cx + s * 0.14, cy - s * 0.1, s * 0.62, col=(120, 130, 150), bg=bg)
        icon_cloud(c, cx - s * 0.04, cy + s * 0.08, s * 0.9, bg=bg)
    elif kind in ("rain", "showers"):
        if kind == "showers":
            icon_sun(c, cx - s * 0.16, cy - s * 0.2, s * 0.7)
        icon_cloud(c, cx, cy - s * 0.08, s * 0.9, col=(176, 186, 204), bg=bg)
        for i, dx in enumerate((-0.2, 0.0, 0.2)):
            x0, y0 = cx + dx * s, cy + s * 0.22 + (i % 2) * s * 0.05
            c.line([(x0, y0), (x0 - s * 0.06, y0 + s * 0.16)], RAIN, width=max(2, s * 0.05))
    elif kind == "thunder":
        icon_cloud(c, cx, cy - s * 0.1, s * 0.9, col=(132, 142, 162), bg=bg)
        x, y = cx + s * 0.02, cy + s * 0.08
        c.poly([(x + s * 0.06, y), (x - s * 0.12, y + s * 0.2), (x - s * 0.01, y + s * 0.2), (x - s * 0.08, y + s * 0.38),
                (x + s * 0.13, y + s * 0.14), (x + s * 0.02, y + s * 0.14), (x + s * 0.1, y)], BOLT)
        for dx in (-0.25, 0.25):
            x0, y0 = cx + dx * s, cy + s * 0.22
            c.line([(x0, y0), (x0 - s * 0.05, y0 + s * 0.13)], RAIN, width=max(2, s * 0.045))
    elif kind == "wind":
        for i, (w, dy) in enumerate(((0.6, -0.15), (0.75, 0.02), (0.5, 0.19))):
            c.line([(cx - s * 0.35, cy + dy * s), (cx - s * 0.35 + w * s, cy + dy * s)], (176, 186, 204), max(2, s * 0.05))


def drop(c, cx, cy, s, col):
    """Rain drop, s = height."""
    r = s * 0.3
    c.circle(cx, cy + s * 0.2, r, fill=col)
    c.poly([(cx, cy - s * 0.5), (cx - r * 0.92, cy + s * 0.08), (cx + r * 0.92, cy + s * 0.08)], col)


def tri(c, cx, cy, s, up, col):
    if up:
        c.poly([(cx, cy - s * 0.6), (cx - s * 0.55, cy + s * 0.35), (cx + s * 0.55, cy + s * 0.35)], col)
    else:
        c.poly([(cx, cy + s * 0.6), (cx - s * 0.55, cy - s * 0.35), (cx + s * 0.55, cy - s * 0.35)], col)


def pill(c, x, y, text, size, fg, bg, anchor="l", pad=12, h=None, bold=True):
    """Pill with text; y = vertical centre."""
    w = c.tw(text, size, bold) + 2 * pad
    h = h or size * 1.7
    if anchor == "r":
        x -= w
    elif anchor == "m":
        x -= w / 2
    c.rect(x, y - h / 2, w, h, bg, r=h / 2)
    c.text(x + pad, y, text, size, fg, anchor="lm", bold=bold)
    return w


# ---------------------------------------------------------------- page parts


def windsock(c, px, ground_y, top_y, kmh, from_deg, gust, lull, phase=0.0):
    """The windsock seen from the side: it points left or right with the downwind east/west component (the compass
    next to it gives the exact direction), lifts from hanging to straight out at 15 kt and is shorter when limp, so it
    never reaches below the ground line. ``phase`` (radians) moves it: the whole sock bobs a few degrees up and down and
    the tail waves (more when gusty); a still frame is phase 0."""
    kt = kmh / 1.852
    e = min(1.0, kt / 15.0)
    theta = math.radians(8 + 82 * e ** 0.7)      # angle from hanging (0) to straight out (90)
    s = 1.0 if math.sin(math.radians((from_deg + 180) % 360)) >= -1e-9 else -1.0   # +1: points right (downwind east)
    L_out = 170.0
    # the tail (with its radius and the bob) stays above the ground line: a limp sock is shorter, as fabric crumples
    room = max(30.0, (ground_y - 6) - (top_y + 4) - 22)
    L = min(L_out, room / max(math.cos(max(0.0, theta - math.radians(10))), 1e-3))
    # a sock pointing left stands further right, so its tail stays clear of the compass at the left of the card
    pole = px + (0.45 * L_out if s < 0 else 0.0)
    gusty = 0.0 if gust is None or lull is None or kmh <= 0 else min(1.0, max(0.0, (gust - lull) / max(kmh, 1.0)))
    bob = math.radians((2.0 + 4.0 * gusty) * math.sin(phase)) if phase else 0.0
    # ground and shadow
    c.ellipse(pole, ground_y, 60, 12, fill=mix(CARD, BG, 0.5), outline=(46, 54, 70), width=1.5)
    sh = min(L * math.sin(theta) * 0.8, 140)
    c.line([(pole, ground_y), (pole + s * sh, ground_y)], (12, 15, 21), width=8)
    # pole
    c.line([(pole, ground_y), (pole, top_y - 8)], (150, 158, 174), width=5)
    c.circle(pole, top_y - 12, 6, fill=(196, 202, 214))
    lit = min(5, int(kt / 3 + 1e-9))                                # stripes the wind fills
    nodes = [(pole + 6 * s, top_y + 4)]
    dirs = []
    for i in range(5):
        t_i = theta if i < lit else max(math.radians(4), theta - math.radians(12 * (i - lit + 1)))
        t_i += bob
        if phase and i >= 2:
            t_i += math.radians((1.5 + 3.0 * gusty) * math.sin(phase * 1.7 + i * 0.9))   # tail wave
        t_i = max(0.0, min(math.radians(98), t_i))
        dx, dy = s * math.sin(t_i), math.cos(t_i)
        x0, y0 = nodes[-1]
        nodes.append((x0 + dx * L / 5, y0 + dy * L / 5))
        dirs.append((dx, dy))
    radii = [22 - 10 * i / 5 for i in range(6)]
    norms = []                                      # the side facing up is lit; same side all along: no twist
    for i in range(6):
        if i == 0:
            tx, ty = dirs[0]
        elif i == 5:
            tx, ty = dirs[4]
        else:
            tx, ty = dirs[i - 1][0] + dirs[i][0], dirs[i - 1][1] + dirs[i][1]
        n = math.hypot(tx, ty) or 1.0
        norms.append((s * ty / n, -s * tx / n))
    orange, white = (255, 106, 0), (240, 242, 246)
    ang = math.degrees(math.atan2(dirs[0][1], dirs[0][0]))
    _ring(c, nodes[0], radii[0], ang, (70, 30, 6), (172, 178, 190))
    for i in range(5):
        base = orange if i % 2 == 0 else white
        if i >= lit and e < 1:
            base = mix(base, CARD, 0.18)
        tones = [mix(base, (255, 255, 255), 0.18), base, mix(base, (0, 0, 0), 0.30)]
        bands = [(1.0, 0.45), (0.45, -0.35), (-0.35, -1.0)]
        (ax, ay), (bx, by) = nodes[i], nodes[i + 1]
        (n0x, n0y), (n1x, n1y) = norms[i], norms[i + 1]
        r0, r1 = radii[i], radii[i + 1]
        for tone, (u0, u1) in zip(tones, bands):
            pts = [(ax + n0x * r0 * u0, ay + n0y * r0 * u0), (bx + n1x * r1 * u0, by + n1y * r1 * u0),
                   (bx + n1x * r1 * u1, by + n1y * r1 * u1), (ax + n0x * r0 * u1, ay + n0y * r0 * u1)]
            c.poly(pts, tone)
    tx_, ty_ = nodes[5]
    ang_t = math.degrees(math.atan2(dirs[4][1], dirs[4][0]))
    _ring(c, (tx_, ty_), radii[5], ang_t, (120, 48, 8), None, squash=0.32)
    c.line([(pole, top_y - 2), nodes[0]], (150, 158, 174), width=3)     # swivel arm


def _ring(c, centre, r, axis_deg, inner, rim, squash=0.38):
    """Hoop seen at an angle: an ellipse whose short axis lies along the sock."""
    cx, cy = centre
    a = math.radians(axis_deg)
    pts = []
    for i in range(40):
        t = 2 * math.pi * i / 40
        u, w = r * squash * math.cos(t), r * math.sin(t)
        pts.append((cx + u * math.cos(a) - w * math.sin(a), cy + u * math.sin(a) + w * math.cos(a)))
    c.poly(pts, inner, outline=rim, width=2.5 if rim else 1)



def _hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def moon(c, cx, cy, r, lit, waxing):
    dark, light = (40, 45, 58), MOON
    c.circle(cx, cy, r, fill=dark)
    k = 1 - 2 * lit
    pts_edge, pts_term = [], []
    n = 60
    for i in range(n + 1):
        yy = -r + 2 * r * i / n
        xx = math.sqrt(max(0.0, r * r - yy * yy))
        pts_edge.append((xx, yy))
        pts_term.append((k * xx, yy))
    pts = pts_edge + list(reversed(pts_term))
    sgn = 1 if waxing else -1
    c.poly([(cx + sgn * px, cy + py) for px, py in pts], light)
    for ox, oy, cr in ((-0.3, -0.2, 0.16), (0.25, 0.3, 0.12), (0.1, -0.45, 0.08), (0.42, -0.05, 0.1)):
        c.circle(cx + ox * r, cy + oy * r, cr * r, fill=mix(light, (150, 156, 172), 0.35) if True else None)
    # re-darken craters on the unlit side
    c.poly([(cx - sgn * px, cy + py) for px, py in pts_edge] + [(cx + sgn * px, cy + py) for px, py in reversed(pts_term)],
           dark)
    c.circle(cx, cy, r, outline=(70, 76, 92), width=1.5)



# ---------------------------------------------------------------- meteorological symbols (pro)
AMBER = (255, 170, 40)      # warn level only
RED = (255, 76, 64)         # alarm level only
UNKNOWN = (96, 100, 110)    # unknown / blanked
T_LINE = (236, 120, 100)    # series identity in the meteogram (not a state colour)
TD_LINE = (110, 200, 150)
P_LINE = (176, 160, 230)

def kt(kmh):
    return kmh / 1.852


def state_col(level):
    return {0: TXT, 1: AMBER, 2: RED, -1: UNKNOWN}[level]


def gust_level(g):
    return 2 if g >= ALARM_KMH else 1 if g >= WARN_KMH else 0


# ---------------------------------------------------------------- meteorological symbols
def barb(c, x, y, from_deg, knots, length, col, width=2.0, calm_r=6):
    """Wind barb rooted at (x, y), shaft toward the from-bearing; feathers on the northern-hemisphere side."""
    k5 = int(round(knots / 5.0)) * 5
    if k5 < 5:
        c.circle(x, y, calm_r, outline=col, width=width)
        c.circle(x, y, calm_r * 0.45, outline=col, width=width)
        return
    ex, ey = pol(x, y, length, from_deg)
    c.line([(x, y), (ex, ey)], col, width=width)
    ux, uy = (ex - x) / length, (ey - y) / length            # outward along the shaft
    fx, fy = pol(0, 0, 1, from_deg + 90)                       # feather side
    fl = length * 0.42
    step = length * 0.13
    pos = 0.0
    n50, rest = divmod(k5, 50)
    n10, n5 = divmod(rest, 10)
    lean = 0.35
    for _ in range(n50):
        bx, by = ex - ux * pos, ey - uy * pos
        b2x, b2y = ex - ux * (pos + step * 1.3), ey - uy * (pos + step * 1.3)
        c.poly([(bx, by), (b2x, b2y), (bx + fx * fl + ux * fl * lean * 0, by + fy * fl)], col)
        pos += step * 1.6
    for _ in range(n10):
        bx, by = ex - ux * pos, ey - uy * pos
        c.line([(bx, by), (bx + (fx + ux * lean) * fl, by + (fy + uy * lean) * fl)], col, width=width)
        pos += step
    for i in range(n5):
        if pos == 0:
            pos = step
        bx, by = ex - ux * pos, ey - uy * pos
        c.line([(bx, by), (bx + (fx + ux * lean) * fl * 0.5, by + (fy + uy * lean) * fl * 0.5)], col, width=width)
        pos += step


TEND_GLYPH = {0: [(0, 1), (0.5, 0), (1, 0.5)], 1: [(0, 1), (0.5, 0), (1, 0)], 2: [(0, 1), (1, 0)],
              3: [(0, 0.5), (0.4, 1), (1, 0)], 4: [(0, 0.5), (1, 0.5)], 5: [(0, 0), (0.6, 1), (1, 0.5)],
              6: [(0, 0), (0.5, 1), (1, 1)], 7: [(0, 0), (1, 1)], 8: [(0, 0), (0.5, 0), (1, 1)]}


def tendency_glyph(c, x, y, code, w, h, col, width=2.0):
    """WMO code table 0200 shape in the box (x, y) - (x+w, y+h)."""
    c.line([(x + px * w, y + py * h) for px, py in TEND_GLYPH[code]], col, width=width)


def tendency_code(series_3h):
    a, m, b = series_3h[0], series_3h[len(series_3h) // 2], series_3h[-1]
    d1, d2, net = m - a, b - m, b - a
    if abs(net) < 0.1 and abs(d1) < 0.3:
        return 4
    if net > 0:
        if d1 > 0 and d2 < -0.1:
            return 0
        if d1 > 0 and abs(d2) <= 0.1:
            return 1
        if d1 <= 0.1 and d2 > 0:
            return 3
        return 2
    if d1 < 0 and d2 > 0.1:
        return 5
    if d1 < 0 and abs(d2) <= 0.1:
        return 6
    if d1 >= -0.1 and d2 < 0:
        return 8
    return 7


def tendency_word(dp):
    ad = abs(dp)
    if ad < 0.1:
        return "steady"
    return ("rising" if dp > 0 else "falling") + (" slowly" if ad <= 1.5 else "" if ad <= 3.5 else " quickly" if ad <= 6
                                                    else " very rapidly")


def ts_symbol(c, x, y, s, col, rain=True):
    """Present weather: thunderstorm (WMO ww 95 style) - bracket with a bolt, rain dot above."""
    c.line([(x - s * 0.35, y - s * 0.45), (x - s * 0.35, y + s * 0.5)], col, width=2.5)
    c.line([(x - s * 0.35, y - s * 0.45), (x + s * 0.3, y - s * 0.45), (x + s * 0.02, y + s * 0.05),
            (x + s * 0.3, y + s * 0.05), (x + s * 0.08, y + s * 0.42)], col, width=2.5)
    c.poly([(x + s * 0.08, y + s * 0.55), (x - s * 0.02, y + s * 0.34), (x + s * 0.2, y + s * 0.36)], col)
    if rain:
        c.circle(x - s * 0.02, y - s * 0.78, s * 0.11, fill=col)

