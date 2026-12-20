"""Design mockup: ttywall weather page on a graphics display (1920x1080). Synthetic data only, not product code.

Run: python docs/design/weather-mockup.py   -> weather-mockup.png and weather-mockup-storm.png next to it.
Everything is drawn at SS x size with flat fills and reduced with LANCZOS (anti-aliasing without gradients, so the
picture survives RGB565 on a framebuffer)."""
from __future__ import annotations

import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
SANS_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
W, H, SS = 1920, 1080, 3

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


# ---------------------------------------------------------------- canvas (coordinates in 1x pixels)
_fonts = {}


def F(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(SANS_B if bold else SANS, round(size * SS))
    return _fonts[key]


class C:
    def __init__(self):
        self.img = Image.new("RGB", (W * SS, H * SS), BG)
        self.d = ImageDraw.Draw(self.img)

    @staticmethod
    def p(v):
        return round(v * SS)

    def rect(self, x, y, w, h, fill, r=0, outline=None, width=1):
        box = [self.p(x), self.p(y), self.p(x + w) - 1, self.p(y + h) - 1]
        self.d.rounded_rectangle(box, radius=self.p(r), fill=fill, outline=outline, width=self.p(width) if outline else 0)

    def circle(self, cx, cy, r, fill=None, outline=None, width=1):
        self.d.ellipse([self.p(cx - r), self.p(cy - r), self.p(cx + r), self.p(cy + r)], fill=fill, outline=outline,
                       width=self.p(width) if outline else 0)

    def ellipse(self, cx, cy, rx, ry, fill=None, outline=None, width=1):
        self.d.ellipse([self.p(cx - rx), self.p(cy - ry), self.p(cx + rx), self.p(cy + ry)], fill=fill,
                       outline=outline, width=self.p(width) if outline else 0)

    def poly(self, pts, fill, outline=None, width=1):
        self.d.polygon([(self.p(x), self.p(y)) for x, y in pts], fill=fill, outline=outline,
                       width=self.p(width) if outline else 0)

    def line(self, pts, fill, width=1, round_cap=True):
        q = [(self.p(x), self.p(y)) for x, y in pts]
        self.d.line(q, fill=fill, width=self.p(width), joint="curve")
        if round_cap and width >= 2:
            for x, y in (pts[0], pts[-1]):
                self.circle(x, y, width / 2, fill=fill)

    def arc(self, cx, cy, r, b0, b1, width, fill, caps=False):
        """Arc along compass bearings b0 -> b1 (clockwise, 0 = up), centreline radius r."""
        R = r + width / 2
        if b1 - b0 <= 0.01:
            return
        self.d.arc([self.p(cx - R), self.p(cy - R), self.p(cx + R), self.p(cy + R)], b0 - 90, b1 - 90, fill=fill,
                   width=self.p(width))
        if caps:
            for b in (b0, b1):
                x, y = pol(cx, cy, r, b)
                self.circle(x, y, width / 2, fill=fill)

    def text(self, x, y, s, size, fill, anchor="ls", bold=False):
        self.d.text((self.p(x), self.p(y)), s, font=F(size, bold), fill=fill, anchor=anchor)
        return self.tw(s, size, bold)

    @staticmethod
    def tw(s, size, bold=False):
        return F(size, bold).getlength(s) / SS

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

    def save(self, path):
        self.img.resize((W, H), Image.LANCZOS).save(path, optimize=True)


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
def header(c, d):
    y = 66   # baseline
    c.text(32, y, d["place"], 44, TXT, bold=True)
    x = 32 + c.tw(d["place"], 44, True) + 22
    c.circle(x + 7, y - 16, 7, fill=LIVE)
    c.circle(x + 7, y - 16, 12, outline=mix(LIVE, BG, 0.6), width=2)
    c.caps(x + 26, y - 9, "Live", 17, LIVE)
    x += 90
    if d.get("alert"):
        pill(c, x, y - 15, d["alert"], 17, (30, 8, 8), CRIT, pad=16, h=34)
    # condition in the middle
    mx = 1010 if d.get("alert") else 960
    cond = d["condition"]
    tw = c.tw(cond, 34) + 76 + 190
    x0 = mx - tw / 2
    icon(c, d["icon"], x0 + 30, y - 16, 64, bg=BG)
    c.text(x0 + 76, y - 4, cond, 34, TXT)
    hi, lo, pp = d["fc"][0][2], d["fc"][0][3], d["fc"][0][4]
    sx = x0 + 76 + c.tw(cond, 34) + 22
    c.text(sx, y - 4, f"{hi}°", 24, HOT)
    sx += c.tw(f"{hi}°", 24) + 10
    c.text(sx, y - 4, f"{lo}°", 24, COLD)
    sx += c.tw(f"{lo}°", 24) + 18
    drop(c, sx + 6, y - 13, 16, RAIN)
    c.text(sx + 18, y - 4, f"{pp}%", 24, SOFT)
    # clock right
    c.text(1888, y + 4, d["clock"], 64, TXT, anchor="rs")
    cw = c.tw(d["clock"], 64)
    c.text(1888 - cw - 24, y - 26, d["weekday"], 22, SOFT, anchor="rs")
    c.text(1888 - cw - 24, y + 2, d["date"], 22, LABEL, anchor="rs")


def temperature_card(c, x, y, w, h, d):
    t = d["temp"]
    tc = temp_col(t)
    c.card(x, y, w, h, "Outdoor temperature", tc, note="°C")
    # thermometer: fixed scale -10..40
    tx, top, bot = x + 46, y + 74, y + 316
    tmin, tmax = -10, 40

    def ty(v):
        return bot - (min(max(v, tmin), tmax) - tmin) / (tmax - tmin) * (bot - top)

    c.rect(tx - 11, top - 11, 22, bot - top + 30, TRACK, r=11)
    c.circle(tx, bot + 24, 23, fill=TRACK)
    for v in range(tmin, tmax + 1, 10):        # scale steps in the fixed temperature colours
        c.line([(tx + 17, ty(v)), (tx + 23, ty(v))], DIM, width=1.5, round_cap=False)
    c.rect(tx - 6, ty(t), 12, bot - ty(t) + 20, tc, r=6)
    c.circle(tx, bot + 24, 16, fill=tc)
    for v, col in ((d["hi"], HOT), (d["lo"], COLD)):
        yy = ty(v)
        c.poly([(tx - 13, yy), (tx - 22, yy - 6), (tx - 22, yy + 6)], col)
    # hero
    hx = x + 104
    num = f"{t:.1f}"
    nw = c.text(hx, y + 214, num, 150, TXT)
    c.text(hx + nw + 4, y + 214, "°", 110, tc)
    # feels like + trend per hour
    fl_w = c.caps(hx + 4, y + 266, "Feels like", 16)
    c.text(hx + 4 + fl_w + 14, y + 270, f"{d['feels']:.1f}°", 36, FEELS)
    up = d["temp_trend"] >= 0
    tcol = HOT if up else COLD
    s_tr = f"{abs(d['temp_trend']):.1f}°/h"
    trw = c.tw(s_tr, 22)
    c.text(x + w - 26, y + 268, s_tr, 22, SOFT, anchor="rs")
    tri(c, x + w - 26 - trw - 14, y + 260, 16, up, tcol)
    # hi / lo
    for i, (lab, v, tm, col) in enumerate((("High", d["hi"], d["hi_t"], HOT), ("Low", d["lo"], d["lo_t"], COLD))):
        cx = hx + 4 + i * 186
        lw = c.caps(cx, y + 316, lab, 15, LABEL)
        c.text(cx + lw + 10, y + 316, tm, 16, DIM)
        tri(c, cx + 9, y + 346, 16, i == 0, col)
        c.text(cx + 26, y + 360, f"{v:.1f}°", 38, col)
    # 24 h change
    ch = d["temp_24h"]
    word = "warmer" if ch >= 0 else "colder"
    c.text(hx + 4, y + 400, f"{'+' if ch >= 0 else '−'}{abs(ch):.1f}°", 20, HOT if ch >= 0 else COLD)
    c.text(hx + 4 + c.tw("+0.0°", 20) + 10, y + 400, f"{word} than 24 h ago", 20, LABEL)


def wind_card(c, x, y, w, h, d):
    v, g, l = d["wind"], d["gust"], d["lull"]
    f = bft(v)
    col = BFT_COL[f]
    c.card(x, y, w, h, "Wind", col, note="km/h")
    cx, cy, R = x + 240, y + 228, 184
    # --- speed ring (Beaufort colours), 300 degrees with the opening at the bottom
    vmax, b0, span = 100.0, 210.0, 300.0

    def sb(kmh):
        return b0 + min(kmh, vmax) / vmax * span

    edges = [0] + BFT_KMH + [999]
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], vmax)
        if lo >= vmax:
            break
        c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, mix(BFT_COL[i], CARD, 0.82))
    for i in range(len(edges) - 1):     # gust range (lighter), then the speed fill
        lo, hi = edges[i], min(edges[i + 1], g)
        if lo < hi:
            c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, mix(BFT_COL[i], CARD, 0.55))
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], v)
        if lo < hi:
            c.arc(cx, cy, R, sb(lo) + 0.6, sb(hi) - 0.6, 12, BFT_COL[i])
    for kmh, tcol, wd in ((g, TXT, 4), (l, LABEL, 3)):
        c.line([pol(cx, cy, R - 12, sb(kmh)), pol(cx, cy, R + 12, sb(kmh))], tcol, width=wd)
    for kmh in (0, 50, 100):
        px, py = pol(cx, cy, R + 24, sb(kmh) + (-4 if kmh == 0 else 4 if kmh == 100 else 0))
        c.text(px, py, str(kmh), 14, DIM, anchor="mm")
    gx, gy = pol(cx, cy, R + 26, sb(g))
    c.caps(gx, gy + 5, "G", 13, TXT, anchor="m", track=0)
    # --- compass face
    rim = 156
    c.circle(cx, cy, rim + 1, fill=mix(CARD, BG, 0.45))
    # 10-minute spread band inside the rim
    lo, hi = d["dir_min"], d["dir_max"]
    if hi < lo:
        hi += 360
    c.arc(cx, cy, rim - 9, lo, hi, 18, mix(col, CARD, 0.62))
    c.circle(cx, cy, rim, outline=(58, 67, 86), width=2)
    for b in range(0, 360, 10):
        major = b % 90 == 0
        inter = b % 45 == 0
        ln = 16 if major else 11 if inter else 6
        c.line([pol(cx, cy, rim, b), pol(cx, cy, rim - ln, b)], SOFT if major else (92, 102, 122) if inter else (60, 69, 88),
               width=2.5 if inter else 1.5, round_cap=False)
    for i, lab in enumerate(("N", "NE", "E", "SE", "S", "SW", "W", "NW")):
        b = i * 45
        if abs((b - d["dir"] + 180) % 360 - 180) < 14:
            continue   # the arrow sits there
        px, py = pol(cx, cy, rim - 36, b)
        if i % 2 == 0:
            c.text(px, py, lab, 26, TXT if lab == "N" else SOFT, anchor="mm", bold=True)
    # arrowhead on the rim at the FROM bearing, pointing inward
    b = d["dir"]
    tip = pol(cx, cy, rim - 40, b)
    bl = pol(cx, cy, rim + 14, b - 9)
    br = pol(cx, cy, rim + 14, b + 9)
    notch = pol(cx, cy, rim + 2, b)
    c.poly([tip, bl, notch, br], col, outline=mix(col, (0, 0, 0), 0.35), width=1.5)
    # centre: direction, speed, unit
    pt = POINTS16[round(b / 22.5) % 16]
    c.text(cx, cy - 62, f"{pt}  {b:03d}°", 24, col, anchor="ms", bold=True)
    c.text(cx, cy + 40, f"{v:.0f}", 124, TXT, anchor="ms")
    c.text(cx, cy + 72, "km/h", 20, LABEL, anchor="ms")
    # --- right column: windsock, Beaufort, stats
    rx = x + 470
    windsock(c, rx + 104, y + 214, y + 76, v, d["dir"], g, l)
    by = y + 278
    c.circle(rx + 22, by, 20, fill=col)
    c.text(rx + 22, by + 1, str(f), 24, (16, 20, 28), anchor="mm", bold=True)
    c.text(rx + 54, by + 11, BFT_NAME[f], 30, TXT)
    c.caps(rx + 56, by + 38, f"Beaufort {f}  ·  {'gusty' if g - v >= 18 else 'steady'}", 14, LABEL)
    sy = y + 352
    for i, (lab, val, tc) in enumerate((("Gust", g, TXT), ("Lull", l, SOFT), ("10-min avg", d["wind10"], SOFT))):
        sx = rx + i * 106
        c.caps(sx, sy, lab, 15)
        c.value(sx, sy + 44, f"{val:.0f}", None, 40, fill=BFT_COL[bft(val)] if i == 0 else tc)


def windsock(c, px, ground_y, top_y, kmh, from_deg, gust, lull):
    kt = kmh / 1.852
    e = min(1.0, kt / 15.0)
    theta = math.radians(90 * e ** 0.7)          # from hanging (0) to straight out (90)
    hd = math.radians((from_deg + 180) % 360)    # the sock points downwind
    hx, hz = math.sin(hd), math.cos(hd)          # hz > 0: away from the viewer (north is "into" the picture)
    k = 0.38                                     # oblique view: depth shows as height
    # ground ellipse with points of the compass
    c.ellipse(px, ground_y, 72, 17, fill=mix(CARD, BG, 0.5), outline=(46, 54, 70), width=1.5)
    for lab, gx, gy in (("N", 0, -17), ("S", 0, 17), ("E", 72, 0), ("W", -72, 0)):
        c.text(px + gx * 1.2, ground_y + gy * 1.45, lab, 12, DIM, anchor="mm", bold=True)
    L = 210.0
    # shadow on the ground (length = horizontal reach)
    sh = min(L * math.sin(theta) * 0.75, 150)
    c.line([(px, ground_y), (px + hx * sh * 0.9, ground_y - hz * sh * k * 0.9)], (12, 15, 21), width=10)
    # pole
    c.line([(px, ground_y), (px, top_y - 8)], (150, 158, 174), width=5)
    c.circle(px, top_y - 12, 6, fill=(196, 202, 214))
    # centreline of 5 segments; segments past floor(kt/3) go limp
    lit = min(5, int(kt / 3 + 1e-9))
    nodes = [(px + 6 * (1 if hx >= 0 else -1), top_y + 4)]
    dirs = []
    th = theta
    for i in range(5):
        t_i = th if i < lit else max(0.0, th - math.radians(14 * (i - lit + 1)))
        t_i += math.radians(2.5 * math.sin(i * 1.7 + kmh)) * (1 if i >= 3 else 0)   # tail flutter (a still frame of the sway)
        dx = hx * math.sin(t_i)
        dy = -hz * k * math.sin(t_i) + math.cos(t_i)
        seg = L / 5 * (1.0 if i < lit or e >= 1 else 0.92)
        x0, y0 = nodes[-1]
        nodes.append((x0 + dx * seg, y0 + dy * seg))
        dirs.append((dx, dy))
    radii = [24 - 11 * i / 5 for i in range(6)]
    # normals at nodes (averaged tangents)
    norms = []
    for i in range(6):
        if i == 0:
            tx, ty = dirs[0]
        elif i == 5:
            tx, ty = dirs[4]
        else:
            tx, ty = dirs[i - 1][0] + dirs[i][0], dirs[i - 1][1] + dirs[i][1]
        n = math.hypot(tx, ty) or 1
        nx, ny = -ty / n, tx / n
        if ny > 0 or (abs(ny) < 1e-6 and nx < 0):
            nx, ny = -nx, -ny                     # the normal points up: that side is lit
        norms.append((nx, ny))
    orange, white = (255, 106, 0), (240, 242, 246)
    away = hz > 0.05
    mouth_r = radii[0]
    ang = math.degrees(math.atan2(dirs[0][1], dirs[0][0]))
    if not away:
        _ring(c, nodes[0], mouth_r, ang, (70, 30, 6), (172, 178, 190))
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
    # tail opening
    tx_, ty_ = nodes[5]
    ang_t = math.degrees(math.atan2(dirs[4][1], dirs[4][0]))
    _ring(c, (tx_, ty_), radii[5], ang_t, (120, 48, 8) if 4 % 2 == 0 else (150, 150, 156), None, squash=0.32)
    if away:
        _ring(c, nodes[0], mouth_r, ang, (70, 30, 6), (172, 178, 190))
    # swivel arm
    c.line([(px, top_y - 2), nodes[0]], (150, 158, 174), width=3)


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


def pressure_card(c, x, y, w, h, d):
    p, p3 = d["press"], d["press_3h"]
    dp = p - p3
    trend_col = GOOD if dp > 0.1 else CRIT if dp < -3.5 else WARN if dp < -0.1 else SOFT
    c.card(x, y, w, h, "Barometer", PRESS, note="hPa")
    cx, cy, R = x + w / 2, y + 222, 142
    lo_p, hi_p, b0, span = 950.0, 1050.0, 225.0, 270.0

    def pb(v):
        return b0 + (min(max(v, lo_p), hi_p) - lo_p) / (hi_p - lo_p) * span

    c.arc(cx, cy, R, pb(lo_p), pb(hi_p), 14, TRACK, caps=True)
    # zone words along the outside, dim
    for v, word in ((962, "Stormy"), (985, "Rain"), (1005, "Change"), (1025, "Fair"), (1044, "Dry")):
        px, py = pol(cx, cy, R + 32, pb(v))
        c.caps(px, py + 5, word, 12, DIM, anchor="m", track=0.1, bold=False)
    for v in range(950, 1051, 10):
        c.line([pol(cx, cy, R - 12, pb(v)), pol(cx, cy, R - (20 if v % 50 == 0 else 16), pb(v))],
               (78, 88, 108), width=1.5, round_cap=False)
    # change over 3 h: the arc between the ghost hand and now
    a, b = sorted((pb(p3), pb(p)))
    c.arc(cx, cy, R, a, b, 14, trend_col, caps=True)
    # ghost marker (3 h ago): hollow triangle
    gb = pb(p3)
    c.poly([pol(cx, cy, R - 12, gb), pol(cx, cy, R - 30, gb - 4.5), pol(cx, cy, R - 30, gb + 4.5)],
           mix(CARD, LABEL, 0.25), outline=LABEL, width=1.5)
    # now marker: solid triangle on the rim pointing inward
    nb = pb(p)
    c.poly([pol(cx, cy, R - 4, nb), pol(cx, cy, R + 24, nb - 6), pol(cx, cy, R + 24, nb + 6)], TXT)
    for v in (950, 1050):
        px, py = pol(cx, cy, R, pb(v))
        c.text(px, py + 30, str(v), 14, DIM, anchor="ms")
    c.text(cx, cy + 14, f"{p:.1f}", 66, TXT, anchor="ms")
    c.text(cx, cy + 44, "hPa", 18, LABEL, anchor="ms")
    # trend word in shipping-forecast terms
    ad = abs(dp)
    word = ("Steady" if ad < 0.1 else ("Rising" if dp > 0 else "Falling") + (
        " slowly" if ad <= 1.5 else "" if ad <= 3.5 else " quickly" if ad <= 6 else " very rapidly"))
    tw = c.tw(word, 21, True)
    if ad >= 0.1:
        tri(c, cx - tw / 2 - 2, cy + 83, 14, dp > 0, trend_col)
    c.text(cx + 10, cy + 90, word, 21, trend_col, anchor="ms", bold=True)
    c.text(cx, cy + 118, f"{'+' if dp >= 0 else '−'}{ad:.1f} hPa in 3 h", 18, LABEL, anchor="ms")
    # outlook
    c.caps(x + 26, y + h - 28, "Outlook", 15, LABEL)
    c.text(x + 26 + c.tw("OUTLOOK", 15, True) + 34, y + h - 26, d["outlook"], 24, TXT)


def humidity_card(c, x, y, w, h, d):
    rh, dew = d["rh"], d["dew"]
    word, wcol = (("Dry", WARN) if dew < 5 else ("Comfortable", GOOD) if dew < 16 else ("Humid", WARN) if dew < 20
                  else ("Oppressive", CRIT))
    if rh >= 90:
        word = "Damp"
        wcol = COLD
    c.card(x, y, w, h, "Humidity", HUMID, note="%")
    c.value(x + 26, y + 150, f"{rh:.0f}", "%", 100, fill=TXT, usize=36, ufill=HUMID)
    # 0..100 bar with comfort band 30..60
    bx, bw, by = x + 26, w - 52, y + 178
    c.rect(bx, by, bw, 10, TRACK, r=5)
    c.rect(bx + bw * 0.3, by, bw * 0.3, 10, mix(GOOD, CARD, 0.55), r=0)
    c.rect(bx, by, bw * rh / 100, 10, HUMID, r=5)
    mxp = bx + bw * rh / 100
    c.circle(mxp, by + 5, 9, fill=TXT)
    c.text(bx, by + 30, "0", 13, DIM, anchor="ls")
    c.text(bx + bw * 0.45, by + 30, "comfort", 13, mix(GOOD, LABEL, 0.4), anchor="ms")
    c.text(bx + bw, by + 30, "100", 13, DIM, anchor="rs")
    c.caps(x + 26, y + 238, "Dew point", 15)
    c.text(x + 26, y + 274, f"{dew:.1f}°", 36, temp_col(dew))
    pill(c, x + w - 24, y + 262, word, 18, (14, 18, 26), wcol, anchor="r", pad=12, h=32)


def rain_card(c, x, y, w, h, d):
    today, rate = d["rain_today"], d["rain_rate"]
    _, bword, bcol = rain_band(rate)
    c.card(x, y, w, h, "Rainfall", RAIN, note="mm", edge=mix(bcol, CARD, 0.5) if rate > 7.6 else None)
    # gauge tube
    tx, ttop, tbot, tw = x + 28, y + 62, y + 226, 50
    full = next(s for s in (5, 10, 25, 50, 100, 200, 500) if today <= s)
    c.rect(tx, ttop, tw, tbot - ttop, mix(CARD, BG, 0.5), r=10, outline=(70, 80, 100), width=2)
    fill_h = (tbot - ttop - 6) * today / full
    if fill_h > 0.5:
        c.rect(tx + 4, tbot - 3 - fill_h, tw - 8, fill_h, RAIN, r=6)
        c.rect(tx + 4, tbot - 3 - fill_h, tw - 8, min(4, fill_h), mix(RAIN, (255, 255, 255), 0.35), r=2)
    for i in range(1, 5):
        yy = tbot - 3 - (tbot - ttop - 6) * i / 5
        c.line([(tx + tw - 12, yy), (tx + tw - 3, yy)], (90, 100, 122), width=1.5, round_cap=False)
    c.text(tx + tw + 6, ttop + 12, f"{full}", 13, DIM)
    if rate > 0:   # falling drops while it rains (animated on the device; one still frame here)
        n = 3 if rate < 2.6 else 6 if rate < 7.7 else 10
        for i in range(n):
            ddx = tx + 8 + (i * 37) % (tw - 14)
            ddy = ttop - 4 + (i * 53) % max(1, (tbot - ttop - fill_h - 26))
            c.line([(ddx + 3, ddy), (ddx, ddy + 12)], mix(RAIN, (255, 255, 255), 0.4), width=2)
    # numbers
    nx = x + 108
    c.value(nx, y + 128, f"{today:.1f}", "mm today", 76, usize=22)
    c.caps(nx, y + 170, "Rate", 15)
    rw = c.value(nx + 62, y + 176, f"{rate:.1f}", "mm/h", 36, usize=18)
    pill(c, nx + 62 + rw + 14, y + 164, bword, 16, (14, 18, 26), bcol, pad=11, h=28)
    for i, (lab, val) in enumerate((("Yesterday", d["rain_yday"]), ("Month", d["rain_month"]), ("Year", d["rain_year"]))):
        sx = nx + (0, 138, 250)[i]
        c.caps(sx, y + 208, lab, 14)
        c.text(sx, y + 244, f"{val:.1f}" if val < 100 else f"{val:.0f}", 32, SOFT)
    # 24 h hourly bars
    bx, bw, base, bh = x + 28, w - 56, y + h - 18, 22
    vals = d["rain_hourly"]
    mx_ = max(max(vals), 1.0)
    step = bw / len(vals)
    for i, v in enumerate(vals):
        hh = max(2, bh * v / mx_) if v > 0 else 2
        col = rain_band(v)[2] if v > 0 else TRACK
        c.rect(bx + i * step + 1.5, base - hh, step - 3, hh, col, r=1.5)


def uv_card(c, x, y, w, h, d):
    u = d["uv"]
    col, word = uv_band(u)
    c.card(x, y, w, h, "UV index", col)
    c.text(x + 26, y + 160, f"{u:.0f}", 112, col)
    nw = c.tw(f"{u:.0f}", 112)
    pill(c, x + 26 + nw + 18, y + 104, word.upper(), 18, (14, 18, 26), col, pad=13, h=34)
    c.text(x + 26 + nw + 20, y + 152, f"peak {d['uv_peak']}", 18, LABEL)
    # 12 segments 0..11+ in WHO colours
    sx, sw, sy = x + 26, w - 52, y + 186
    seg = sw / 12
    for i in range(12):
        sc = uv_band(i)[0]
        on = i <= u
        c.rect(sx + i * seg + 1.5, sy, seg - 3, 14 if on else 10, sc if on else mix(sc, CARD, 0.78), r=3)
    c.poly([(sx + (min(u, 11) + 0.5) * seg, sy + 18), (sx + (min(u, 11) + 0.5) * seg - 7, sy + 28),
            (sx + (min(u, 11) + 0.5) * seg + 7, sy + 28)], TXT)
    c.caps(x + 26, y + 250, "Solar", 15)
    c.value(x + 26, y + 280, f"{d['solar']:.0f}", "W/m²", 34, fill=SUN, usize=17, gap=6)
    # share of clear-sky maximum
    frac = min(1.0, d["solar"] / 1000)
    c.rect(x + w - 92, y + 266, 66, 8, TRACK, r=4)
    c.rect(x + w - 92, y + 266, 66 * frac, 8, SUN, r=4)
    c.text(x + w - 26, y + 254, f"{frac * 100:.0f}% clear-sky", 12, DIM, anchor="rs")


def sun_moon_card(c, x, y, w, h, d):
    c.card(x, y, w, h, "Sun & moon", SUN)
    # daylight arc
    rise, sset, now = d["sunrise"], d["sunset"], d["now_min"]
    ax, ay, rx_, ry_ = x + 26 + 104, y + 182, 102, 100
    c.line([(x + 18, ay), (ax + rx_ + 12, ay)], (58, 67, 86), width=2)
    frac = (now - rise) / (sset - rise)
    pts = []
    for i in range(0, 101):
        t = i / 100
        a = math.pi * (1 - t)
        pts.append((ax + rx_ * math.cos(a), ay - ry_ * math.sin(a)))
    for i in range(0, 100, 3):      # dashed path for the whole day
        c.line(pts[i:i + 2], (70, 78, 98), width=2)
    if 0 <= frac <= 1:
        k = round(frac * 100)
        c.line(pts[:k + 1], SUN, width=3)
        sxp, syp = pts[k]
        c.circle(sxp, syp, 22, fill=mix(SUN, CARD, 0.82))
        c.circle(sxp, syp, 15, fill=mix(SUN, CARD, 0.6))
        c.circle(sxp, syp, 10, fill=SUN)
    c.text(x + 26, ay + 30, _hm(rise), 22, SOFT)
    c.text(ax + rx_, ay + 30, _hm(sset), 22, SOFT, anchor="rs")
    c.caps(x + 26, ay + 52, "rise", 12, DIM)
    c.caps(ax + rx_, ay + 52, "set", 12, DIM, anchor="r")
    left = sset - now
    if 0 < left:
        s = f"{left // 60} h {left % 60:02d} min"
        c.value(x + 26, y + h - 22, s, "of daylight left", 28, fill=SUN, usize=16, gap=10)
    # moon
    mx, my, mr = x + w - 72, y + 118, 38
    moon(c, mx, my, mr, d["moon_lit"], d["moon_waxing"])
    c.text(mx, my + mr + 38, f"{d['moon_lit'] * 100:.0f}%", 26, MOON, anchor="ms")
    c.text(mx, my + mr + 60, d["moon_name"], 14, LABEL, anchor="ms")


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


def lightning_card(c, x, y, w, h, d):
    strikes = d["strikes"]          # (minutes ago, km)
    n3 = len(strikes)
    near = min((km for _, km in strikes), default=None)
    lcol = DIM if not strikes else CRIT if near < 10 else WARN if near < 20 else BOLT
    c.card(x, y, w, h, "Lightning", BOLT if strikes else DIM, note="3 h",
           edge=mix(CRIT, CARD, 0.45) if strikes and d["last_ago"] <= 5 and near < 10 else None)
    # quarter rings: radius = distance, angle = age (now at the right, 3 h ago at the top)
    ox, oy = x + 30, y + h - 32
    kmax, rmax = 40.0, 190.0
    bands = ((10, mix(CRIT, CARD, 0.84)), (20, mix(WARN, CARD, 0.88)), (40, mix(CARD, BG, 0.4)))
    for km, bc in reversed(bands):
        r = km / kmax * rmax
        c.d.pieslice([c.p(ox - r), c.p(oy - r), c.p(ox + r), c.p(oy + r)], 270, 360, fill=bc)
    for km in (10, 20, 30, 40):
        r = km / kmax * rmax
        c.arc(ox, oy, r, 0, 90, 1.5, (62, 72, 92))
        c.text(ox + r, oy + 18, f"{km}" + (" km" if km == 40 else ""), 13, DIM, anchor="ms")
    c.text(ox + 4, oy - rmax - 8, "3 h ago", 12, DIM, anchor="ls")
    c.circle(ox, oy, 6, fill=TXT)
    for ago, km in sorted(strikes, key=lambda s: -s[0]):
        a = math.radians(90 * min(ago, 180) / 180)
        r = min(km, kmax) / kmax * rmax
        px, py = ox + r * math.cos(a), oy - r * math.sin(a)
        age = min(1.0, ago / 180)
        col = mix(BOLT, (120, 110, 60), age)
        c.circle(px, py, 6 - 3 * age, fill=col)
    if strikes:
        ago, km = min(strikes)
        a = math.radians(90 * ago / 180)
        r = km / kmax * rmax
        c.circle(ox + r * math.cos(a), oy - r * math.sin(a), 12, outline=TXT, width=2)
    # stats
    sx = x + w - 26
    c.text(sx, y + 120, str(n3), 72, lcol if strikes else SOFT, anchor="rs")
    c.caps(sx, y + 144, "strikes", 14, LABEL, anchor="r")
    c.caps(sx, y + 180, "Last", 14, LABEL, anchor="r")
    c.value(sx, y + 216, f"{d['last_km']:.0f}", "km", 34, fill=lcol if strikes else SOFT, anchor="r", usize=16)
    c.text(sx, y + 240, d["last_ago_s"], 16, LABEL, anchor="rs")


def forecast_card(c, x, y, w, h, d):
    c.card(x, y, w, h, "Next 5 days", (150, 170, 200), note="Open-Meteo")
    cols = d["fc"][1:]
    cw = (w - 40) / len(cols)
    for i, (day, kind, hi, lo, pp) in enumerate(cols):
        cx0 = x + 20 + i * cw
        if i:
            c.line([(cx0, y + 64), (cx0, y + h - 20)], GRID, width=1, round_cap=False)
        c.caps(cx0 + 18, y + 80, day, 16, SOFT)
        pc = RAIN if pp >= 40 else mix(RAIN, LABEL, 0.55)
        pw_ = c.tw(f"{pp}%", 16)
        c.text(cx0 + cw - 16, y + 80, f"{pp}%", 16, pc, anchor="rs")
        drop(c, cx0 + cw - 16 - pw_ - 9, y + 74, 13, pc)
        icon(c, kind, cx0 + 50, y + 128, 66)
        tx = cx0 + 98
        c.text(tx, y + 128, f"{hi}°", 34, temp_col(hi))
        c.text(tx, y + 158, f"{lo}°", 24, mix(temp_col(lo), LABEL, 0.45))


def history_card(c, x, y, w, h, d):
    c.card(x, y, w, h, "Last 24 hours", (150, 170, 200))
    pw = (w - 52 - 2 * 36) / 3
    px0 = [x + 26 + i * (pw + 36) for i in range(3)]
    top, bot = y + 86, y + h - 34
    # temperature
    tv = d["hist_temp"]
    x0 = px0[0]
    lo_i, hi_i = tv.index(min(tv)), tv.index(max(tv))
    c.caps(x0, y + 70, "Temperature", 14, LABEL)
    vmin, vmax = min(tv) - 2, max(tv) + 2

    def ty(v):
        return bot - (v - vmin) / (vmax - vmin) * (bot - top)

    n = len(tv)
    xs = [x0 + pw * i / (n - 1) for i in range(n)]
    for i in range(n - 1):
        c.line([(xs[i], ty(tv[i])), (xs[i + 1], ty(tv[i + 1]))], temp_col((tv[i] + tv[i + 1]) / 2), width=3)
    for idx, col, up in ((hi_i, HOT, True), (lo_i, COLD, False)):
        c.circle(xs[idx], ty(tv[idx]), 5, fill=col)
        lx = min(max(xs[idx], x0 + 18), x0 + pw - 30)
        c.text(lx, ty(tv[idx]) + (-12 if up else 24), f"{tv[idx]:.1f}°", 15, col, anchor="ms")
    _axis(c, x0, pw, bot)
    # pressure
    pv = d["hist_press"]
    x0 = px0[1]
    c.caps(x0, y + 70, "Pressure", 14, LABEL)
    c.text(x0 + pw, y + 70, f"{pv[0]:.0f} → {pv[-1]:.0f}", 14, PRESS, anchor="rs")
    pmin, pmax = min(pv) - 1.5, max(pv) + 1.5
    xs = [x0 + pw * i / (len(pv) - 1) for i in range(len(pv))]
    pts = [(xs[i], bot - (v - pmin) / (pmax - pmin) * (bot - top)) for i, v in enumerate(pv)]
    c.poly(pts + [(xs[-1], bot), (xs[0], bot)], mix(PRESS, CARD, 0.85))
    c.line(pts, PRESS, width=3)
    c.circle(*pts[-1], 5, fill=TXT)
    _axis(c, x0, pw, bot)
    # wind gust bars + mean line
    gv, mv = d["hist_gust"], d["hist_wind"]
    x0 = px0[2]
    c.caps(x0, y + 70, "Wind & gusts", 14, LABEL)
    c.text(x0 + pw, y + 70, f"max {max(gv):.0f} km/h", 14, BFT_COL[bft(max(gv))], anchor="rs")
    gmax = max(max(gv) * 1.1, 30)
    step = pw / len(gv)
    for i, v in enumerate(gv):
        hh = (bot - top) * v / gmax
        c.rect(x0 + i * step + 1.5, bot - hh, step - 3, hh, mix(BFT_COL[bft(v)], CARD, 0.25), r=1.5)
    pts = [(x0 + (i + 0.5) * step, bot - (bot - top) * v / gmax) for i, v in enumerate(mv)]
    c.line(pts, TXT, width=2)
    _axis(c, x0, pw, bot)


def _axis(c, x0, pw, bot):
    c.line([(x0, bot), (x0 + pw, bot)], (52, 60, 78), width=1.5, round_cap=False)
    for i, lab in enumerate(("−24 h", "−12 h", "now")):
        c.text(x0 + pw * i / 2, bot + 18, lab, 12, DIM, anchor=("ls", "ms", "rs")[i])


# ---------------------------------------------------------------- page
def page(d, path):
    c = C()
    header(c, d)
    m, g = 32, 24
    ya, ha = 112, 428
    temperature_card(c, m, ya, 500, ha, d)
    wind_card(c, m + 500 + g, ya, 820, ha, d)
    pressure_card(c, m + 500 + g + 820 + g, ya, 1856 - 500 - 820 - 2 * g, ha, d)
    yb, hb = ya + ha + g, 292
    widths = [300, 470, 280, 380]
    widths.append(1856 - sum(widths) - 4 * g)
    fns = [humidity_card, rain_card, uv_card, sun_moon_card, lightning_card]
    xx = m
    for fn, wd in zip(fns, widths):
        fn(c, xx, yb, wd, hb, d)
        xx += wd + g
    yc = yb + hb + g
    hc = H - 20 - yc
    forecast_card(c, m, yc, 860, hc, d)
    history_card(c, m + 860 + g, yc, 1856 - 860 - g, hc, d)
    c.save(path)
    print("wrote", path)


def _series(n, f, lo=None, hi=None):
    v = [f(i / (n - 1)) for i in range(n)]
    if lo is not None:
        a, b = min(v), max(v)
        v = [lo + (x - a) / (b - a) * (hi - lo) for x in v]
    return v


def data_calm():
    hours = [0, 0, 0, 0, 0, 0, 0.2, 0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    return dict(
        place="Northfield", clock="14:27", weekday="Saturday", date="13 June 2026",
        condition="Partly cloudy", icon="partly",
        temp=21.4, hi=23.1, hi_t="13:52", lo=11.8, lo_t="05:41", feels=21.9, temp_24h=3.2, temp_trend=0.4,
        wind=14, gust=23, lull=7, wind10=12, dir=225, dir_min=205, dir_max=252,
        press=1016.4, press_3h=1017.6, outlook="Fair, cloud increasing later",
        rh=58, dew=12.8,
        rain_today=0.4, rain_rate=0.0, rain_yday=3.2, rain_month=41.6, rain_year=388.2, rain_hourly=hours,
        uv=6, uv_peak="7 at 13:10", solar=742,
        sunrise=4 * 60 + 42, sunset=21 * 60 + 31, now_min=14 * 60 + 27, moon_lit=0.78, moon_waxing=True,
        moon_name="Waxing gibbous",
        strikes=[], last_km=22, last_ago=99999, last_ago_s="4 d ago",
        fc=[("Sat", "partly", 23, 12, 10), ("Sun", "sun", 24, 13, 0), ("Mon", "partly", 22, 12, 10),
            ("Tue", "rain", 17, 11, 80), ("Wed", "thunder", 19, 12, 60), ("Thu", "cloudy", 21, 13, 20)],
        hist_temp=_series(48, lambda t: 16.5 - 4.6 * math.cos(2 * math.pi * (t - 0.08)) + 0.4 * math.sin(17 * t), 11.8, 23.1),
        hist_press=_series(48, lambda t: 1018.6 - 2.2 * t ** 1.6 + 0.25 * math.sin(9 * t)),
        hist_gust=_series(24, lambda t: 10 + 13 * max(0, math.sin(math.pi * (t - 0.25) / 0.75)) + 3 * math.sin(11 * t)),
        hist_wind=_series(24, lambda t: 5 + 8 * max(0, math.sin(math.pi * (t - 0.25) / 0.75)) + 1.5 * math.sin(7 * t)),
    )


def data_storm():
    hours = [0, 0, 0, 0, 0, 0, 0.2, 0.2, 0, 0, 0, 0, 0, 0, 0, 0.4, 2.1, 6.8, 14.9, 7.4, 0, 0, 0, 0]
    hours = hours[6:] + [0.6, 3.9, 11.2, 15.5, 0, 0][:6]
    import random
    rnd = random.Random(7)
    strikes = []
    for _ in range(47):   # (minutes ago, km): the cell approaches over 3 h
        ago = rnd.uniform(0, 175)
        km = max(2.5, 4 + ago * 0.2 + rnd.uniform(-3, 4))
        strikes.append((round(ago, 1), round(km, 1)))
    strikes.append((1.0, 6.0))
    calm = data_calm()
    return dict(
        calm,
        clock="17:46", condition="Thunderstorm", icon="thunder", alert="GALE GUSTS  ·  LIGHTNING 6 KM",
        temp=14.2, feels=11.0, temp_24h=-6.1, temp_trend=-2.8,
        wind=52, gust=81, lull=31, wind10=47, dir=290, dir_min=252, dir_max=318,
        press=998.7, press_3h=1006.2, outlook="Stormy, much rain",
        rh=94, dew=13.3,
        rain_today=31.6, rain_rate=38.2, rain_yday=3.2, rain_month=72.8, rain_year=419.4,
        rain_hourly=hours,
        uv=1, uv_peak="7 at 13:10", solar=64, now_min=17 * 60 + 46,
        strikes=strikes, last_km=6, last_ago=1, last_ago_s="1 min ago",
        fc=[("Sat", "thunder", 23, 12, 90), ("Sun", "showers", 17, 10, 70), ("Mon", "rain", 15, 9, 90),
            ("Tue", "cloudy", 16, 10, 40), ("Wed", "partly", 19, 11, 20), ("Thu", "sun", 21, 12, 0)],
        hist_temp=_series(48, lambda t: (16.5 - 4.6 * math.cos(2 * math.pi * (min(t, 0.9) - 0.08))
                                          - (6.5 * (1 - math.exp(-(t - 0.9) * 40)) if t > 0.9 else 0))),
        hist_press=_series(48, lambda t: 1012.5 - 4 * t - 10 * max(0, t - 0.6) ** 1.4 / 0.4 ** 1.4 * 0.95),
        hist_gust=_series(24, lambda t: 12 + 10 * t + 62 * max(0, (t - 0.7) / 0.3) ** 1.3 + 3 * math.sin(11 * t)),
        hist_wind=_series(24, lambda t: 6 + 6 * t + 40 * max(0, (t - 0.7) / 0.3) ** 1.3 + 1.5 * math.sin(7 * t)),
    )


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else HERE
    page(data_calm(), os.path.join(out, "weather-mockup.png"))
    page(data_storm(), os.path.join(out, "weather-mockup-storm.png"))
