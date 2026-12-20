"""Design mockup v2, "professional" weather page (docs section 10 of weather-graphics.md): instrument row for distance
reading, station plot, 24 h meteogram, observation table, METAR-style line, one quality line. Synthetic data only.

Run: python docs/design/weather-mockup-pro.py -> weather-mockup-pro.png, weather-mockup-pro-storm.png.
Reuses the drawing helpers and data of weather-mockup.py (v1)."""
from __future__ import annotations

import importlib.util
import math
import os
import sys

from PIL import ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("wxv1", os.path.join(HERE, "weather-mockup.py"))
v1 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v1)
from_v1 = ("C", "pol", "mix", "icon", "drop", "tri", "pill", "windsock", "moon", "temp_col", "bft", "uv_band",
           "rain_band", "W", "H", "SS", "BG", "CARD", "CARD_EDGE", "TRACK", "GRID", "LABEL", "DIM", "TXT", "SOFT",
           "RAIN", "SUN", "MOON", "BOLT", "LIVE", "POINTS16", "BFT_NAME", "TEMP_STOPS")
globals().update({k: getattr(v1, k) for k in from_v1})

MONO = os.path.join(HERE, "..", "..", "src", "ttywall", "render", "fonts", "DejaVuSansMono.ttf")
MONO_B = os.path.join(HERE, "..", "..", "src", "ttywall", "render", "fonts", "DejaVuSansMono-Bold.ttf")
AMBER = (255, 170, 40)      # warn level only
RED = (255, 76, 64)         # alarm level only
UNKNOWN = (96, 100, 110)    # unknown / blanked
T_LINE = (236, 120, 100)    # series identity in the meteogram (not a state colour)
TD_LINE = (110, 200, 150)
P_LINE = (176, 160, 230)
WARN_KMH, ALARM_KMH = 50, 75     # wind limits (10-min max gust), configurable in the product
_mf = {}


def MF(size, bold=False):
    k = (size, bold)
    if k not in _mf:
        _mf[k] = ImageFont.truetype(MONO_B if bold else MONO, round(size * SS))
    return _mf[k]


def mono(c, x, y, s, size, fill, anchor="ls", bold=False):
    c.d.text((c.p(x), c.p(y)), s, font=MF(size, bold), fill=fill, anchor=anchor)
    return MF(size, bold).getlength(s) / SS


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


# ---------------------------------------------------------------- header
def header(c, d):
    y = 54
    c.text(32, y, d["place"], 40, TXT, bold=True)
    x = 32 + c.tw(d["place"], 40, True) + 20
    stale = d.get("age_s", 4) > 120
    lc = UNKNOWN if stale else LIVE
    c.circle(x + 7, y - 14, 7, fill=lc)
    c.caps(x + 22, y - 7, "Live" if not stale else "Stale", 16, lc)
    c.text(x + 86, y - 6, f"obs {d['obs']}  ·  {d.get('age_s', 4)} s ago", 18, LABEL)
    # current condition, centred
    cond = d["condition"]
    cw = c.tw(cond, 30) + 60
    cx0 = 1060 - cw / 2
    icon(c, d["icon"], cx0 + 22, y - 14, 52, bg=BG)
    c.text(cx0 + 60, y - 4, cond, 30, TXT)
    c.text(1888, y + 2, d["clock"], 56, TXT, anchor="rs")
    w_ = c.tw(d["clock"], 56)
    c.text(1888 - w_ - 20, y - 22, d["weekday"], 19, SOFT, anchor="rs")
    c.text(1888 - w_ - 20, y + 2, d["date"], 19, LABEL, anchor="rs")
    # METAR-style line + alarms
    y2 = 96
    c.rect(32, y2 - 24, 1856, 34, (15, 19, 27), r=8)
    mono(c, 46, y2, d["metar"], 18, SOFT)
    if d.get("alarms"):
        xx = 1876
        for lvl, txt in reversed(d["alarms"]):
            col = RED if lvl == 2 else AMBER
            w = c.tw(txt, 14, True) + 24
            c.rect(xx - w, y2 - 20, w, 26, col, r=13)
            c.text(xx - w + 12, y2 - 7, txt, 14, (24, 8, 6), anchor="lm", bold=True)
            xx -= w + 10
    else:
        c.caps(1874, y2 - 1, "no alarms", 13, DIM, anchor="r", bold=False)


# ---------------------------------------------------------------- row A
def card(c, x, y, w, h, label, note=None, level=0):
    edge = {1: mix(AMBER, CARD, 0.45), 2: mix(RED, CARD, 0.35)}.get(level)
    c.rect(x, y, w, h, CARD, r=14, outline=edge or CARD_EDGE, width=1.5 if edge else 1)
    c.caps(x + 22, y + 32, label, 15)
    if note:
        c.caps(x + w - 20, y + 32, note, 13, DIM, anchor="r", bold=False)


def temp_card(c, x, y, w, h, d):
    t = d["temp"]
    card(c, x, y, w, h, "Air temperature", "°C · 2 m")
    tx, top, bot = x + 40, y + 62, y + 296
    lo_s, hi_s = -10, 40

    def ty(v):
        return bot - (min(max(v, lo_s), hi_s) - lo_s) / (hi_s - lo_s) * (bot - top)

    c.rect(tx - 9, top - 9, 18, bot - top + 24, TRACK, r=9)
    c.circle(tx, bot + 20, 19, fill=TRACK)
    for v in range(lo_s, hi_s + 1, 10):
        c.line([(tx + 14, ty(v)), (tx + 20, ty(v))], DIM, width=1.5, round_cap=False)
        c.text(tx + 24, ty(v) + 5, f"{v}", 12, DIM)
    col = temp_col(t)
    c.rect(tx - 5, ty(t), 10, bot - ty(t) + 16, col, r=5)
    c.circle(tx, bot + 20, 13, fill=col)
    for v in (d["hi"], d["lo"]):
        c.line([(tx - 14, ty(v)), (tx - 6, ty(v))], SOFT, width=2, round_cap=False)
    hx = x + 96
    c.text(hx, y + 172, f"{t:.1f}", 122, TXT)
    rows = (("max", f"{d['hi']:.1f}", f"@{d['hi_t']}"), ("min", f"{d['lo']:.1f}", f"@{d['lo_t']}"),
            ("Td", f"{d['dew']:.1f}", f"RH {d['rh']:.0f} %"),
            ("feels", f"{d['feels']:.1f}", f"Δ24h {'+' if d['temp_24h'] >= 0 else '−'}{abs(d['temp_24h']):.1f}"))
    for i, (lab, val, extra) in enumerate(rows):
        yy = y + 222 + i * 38
        c.caps(hx + 2, yy, lab, 13, LABEL)
        c.value(hx + 64, yy + 2, val, None, 30, fill=TXT if i < 3 else SOFT)
        c.text(hx + 160, yy, extra, 17, LABEL)
    c.caps(x + w - 20, y + h - 14, "feels: derived", 11, DIM, anchor="r", bold=False)


def wind_card(c, x, y, w, h, d):
    v, g, l, r3 = d["wind"], d["gust"], d["lull"], d["wind3s"]
    lvl = gust_level(g)
    card(c, x, y, w, h, "Wind", f"km/h · true · limits on gust {WARN_KMH} / {ALARM_KMH}", level=lvl)
    calm = kt(v) < 1
    cx, cy, R = x + 196, y + 206, 156
    vmax, b0, span = 100.0, 210.0, 300.0

    def sb(k):
        return b0 + min(k, vmax) / vmax * span

    # limit band on the speed scale (statistic: 10-min max gust)
    c.arc(cx, cy, R, sb(0), sb(WARN_KMH) - 0.6, 9, TRACK)
    c.arc(cx, cy, R, sb(WARN_KMH) + 0.6, sb(ALARM_KMH) - 0.6, 9, mix(AMBER, CARD, 0.72))
    c.arc(cx, cy, R, sb(ALARM_KMH) + 0.6, sb(vmax), 9, mix(RED, CARD, 0.68))
    fill = state_col(gust_level(v)) if gust_level(v) else SOFT
    c.arc(cx, cy, R, sb(0), sb(v), 9, fill)
    for k, col, wd, ln in ((g, state_col(lvl) if lvl else TXT, 3.5, 13), (l, LABEL, 2.5, 10), (r3, (130, 200, 255), 2, 8)):
        c.line([pol(cx, cy, R - ln, sb(k)), pol(cx, cy, R + ln, sb(k))], col, width=wd)
    for k in (0, 25, 50, 75, 100):
        px, py = pol(cx, cy, R + 22, sb(k))
        kc = mix(AMBER, LABEL, 0.3) if k == WARN_KMH else mix(RED, LABEL, 0.3) if k == ALARM_KMH else DIM
        c.text(px, py + 4, str(k), 12, kc, anchor="ms")
    # compass face
    rim = 128
    c.circle(cx, cy, rim + 1, fill=mix(CARD, BG, 0.45))
    lo, hi = d["dir_min"], d["dir_max"]
    if hi < lo:
        hi += 360
    if not calm:
        c.arc(cx, cy, rim - 7, lo, hi, 14, (52, 64, 86))
        for b in (lo, hi):     # 10-min min / max direction markers
            c.line([pol(cx, cy, rim + 2, b), pol(cx, cy, rim - 16, b)], SOFT, width=2)
    c.circle(cx, cy, rim, outline=(66, 75, 94), width=1.5)
    for b in range(0, 360, 10):
        major = b % 90 == 0
        ln = 13 if major else 8 if b % 30 == 0 else 5
        c.line([pol(cx, cy, rim, b), pol(cx, cy, rim - ln, b)], SOFT if major else (78, 88, 108), width=2 if major else 1.2,
               round_cap=False)
    for b in range(0, 360, 30):
        if b % 90:
            px, py = pol(cx, cy, rim - 22, b)
            c.text(px, py + 4, f"{b // 10:02d}", 11, DIM, anchor="ms")
    for i, lab in enumerate("NESW"):
        b = i * 90
        if abs((b - d["dir"] + 180) % 360 - 180) < 12 and not calm:
            continue
        px, py = pol(cx, cy, rim - 26, b)
        c.text(px, py, lab, 20, TXT if lab == "N" else SOFT, anchor="mm", bold=True)
    if not calm:
        b = d["dir"]
        tip = pol(cx, cy, rim - 34, b)
        c.poly([tip, pol(cx, cy, rim + 12, b - 9), pol(cx, cy, rim + 1, b), pol(cx, cy, rim + 12, b + 9)], TXT)
        b3 = d["dir3s"]
        c.poly([pol(cx, cy, rim - 4, b3), pol(cx, cy, rim - 16, b3 - 3), pol(cx, cy, rim - 16, b3 + 3)], (130, 200, 255))
        c.text(cx, cy - 50, f"{b:03d}°  {POINTS16[round(b / 22.5) % 16]}", 20, SOFT, anchor="ms", bold=True)
        c.text(cx, cy + 34, f"{v:.0f}", 104, state_col(gust_level(v)), anchor="ms")
    else:
        c.text(cx, cy + 14, "CALM", 44, SOFT, anchor="ms", bold=True)
    c.caps(cx, cy + 62, "2-min mean", 12, LABEL, anchor="m")
    # windsock as an instrument
    rx = x + 410
    windsock(c, rx + 86, y + 170, y + 58, v, d["dir"], g, l)
    # stripe scale: each stripe ~3 kt, fully out at 15 kt (28 km/h); labels in the source unit
    sx0, sy0, sw = rx + 8, y + 210, 286
    k = kt(v)
    out = min(5, int(k / 3 + 1e-9))
    for i in range(5):
        cx0 = sx0 + i * sw / 5
        on = i < out
        base = (255, 106, 0) if i % 2 == 0 else (236, 238, 242)
        c.rect(cx0 + 1.5, sy0, sw / 5 - 3, 12, base if on else mix(base, CARD, 0.8), r=2)
        c.text(cx0 + sw / 5, sy0 + 30, f"{(i + 1) * 3 * 1.852:.0f}", 12, DIM, anchor="rs")
    c.text(sx0, sy0 + 30, "0", 12, DIM)
    # readout grid: every value with its statistic
    vrb = (hi - lo) >= 60 and kt(v) > 3
    cells = (("2-min mean", f"{v:.0f}", None), ("10-min gust", f"{g:.0f}", state_col(lvl) if lvl else None),
             ("10-min lull", f"{l:.0f}", None), ("3-s", f"{r3:.0f} / {d['dir3s']:03d}°", None),
             ("10-min dir", f"{d['dir_min']:03d}V{d['dir_max']:03d}" if vrb else f"{d['dir_min']:03d}–{d['dir_max']:03d}",
              None),
             ("max gust today", d["gust_max_s"], None))
    for i, (lab, val, col) in enumerate(cells):
        gx = rx + 8 + (i % 3) * 98
        gy = y + 266 + (i // 3) * 54
        c.text(gx, gy, lab, 12, LABEL)
        c.text(gx, gy + 30 if i < 3 else gy + 25, val, 30 if i < 3 else 17, col or (TXT if i < 3 else SOFT))
    f_ = bft(v)
    c.text(sx0 + sw, sy0 - 8, f"Beaufort {f_} {BFT_NAME[f_].lower()}  ·  stripes {out}/5", 12, SOFT, anchor="rs")


def htext(c, x, y, s, size, fill, anchor="ls"):
    c.d.text((c.p(x), c.p(y)), s, font=v1.F(size), fill=fill, anchor=anchor, stroke_width=c.p(4), stroke_fill=CARD)
    return c.tw(s, size)


def plot_card(c, x, y, w, h, d):
    card(c, x, y, w, h, "Station plot", "auto")
    cx, cy = x + w / 2 + 10, y + 192
    col = TXT
    k = kt(d["wind"])
    barb(c, cx, cy, d["dir"], k, 118, col, width=2.6, calm_r=12)
    s = 14
    c.poly([(cx, cy - s), (cx - s * 0.9, cy + s * 0.6), (cx + s * 0.9, cy + s * 0.6)], CARD, outline=col, width=2.5)
    htext(c, cx - 30, cy - 40, f"{d['temp']:.0f}", 40, col, anchor="rs")
    htext(c, cx - 30, cy + 72, f"{d['dew']:.0f}", 40, col, anchor="rs")
    slp = f"{round(d['press'] * 10) % 1000:03d}"
    htext(c, cx + 30, cy - 40, slp, 40, col, anchor="ls")
    dp = d["press"] - d["press_3h"]
    code = tendency_code(d["press_series3h"])
    tw_ = htext(c, cx + 30, cy + 20, f"{'+' if dp >= 0 else '−'}{round(abs(dp) * 10):02d}", 30, col, anchor="ls")
    tendency_glyph(c, cx + 36 + tw_, cy + 2, code, 22, 16, col, width=2.2)
    if d.get("ww") == "ts":
        ts_symbol(c, cx - 104, cy + 22, 30, col)
    # key
    ky = y + h - 46
    c.text(x + 22, ky, f"T, Td °C  ·  SLP {slp} = {d['press']:.1f} hPa", 13, DIM)
    c.text(x + 22, ky + 20, f"barb kt (2-min)  ·  a = {code}  ·  ww derived", 13, DIM)


def baro_card(c, x, y, w, h, d):
    p, p3 = d["press"], d["press_3h"]
    dp = p - p3
    lvl = 1 if dp <= -3.6 else 0
    card(c, x, y, w, h, "Pressure", "hPa · MSL", level=lvl)
    cx, cy, R = x + w / 2, y + 170, 104
    lo_p, hi_p, b0, span = 950.0, 1050.0, 225.0, 270.0

    def pb(v):
        return b0 + (min(max(v, lo_p), hi_p) - lo_p) / (hi_p - lo_p) * span

    c.arc(cx, cy, R, pb(lo_p), pb(hi_p), 10, TRACK, caps=True)
    for v in range(950, 1051, 10):
        big = v % 50 == 0
        c.line([pol(cx, cy, R + 8, pb(v)), pol(cx, cy, R + (18 if big else 13), pb(v))], (90, 100, 120), width=1.5,
               round_cap=False)
        if v in (950, 1050):
            px, py = pol(cx, cy, R + 26, pb(v))
            c.text(px, py + 4, str(v), 12, DIM, anchor="ms")
    a, b = sorted((pb(p3), pb(p)))
    c.arc(cx, cy, R, a, b, 10, state_col(lvl) if lvl else SOFT, caps=True)
    gb = pb(p3)
    c.poly([pol(cx, cy, R - 8, gb), pol(cx, cy, R - 24, gb - 5), pol(cx, cy, R - 24, gb + 5)], CARD, outline=LABEL,
           width=1.5)
    nb = pb(p)
    c.poly([pol(cx, cy, R - 4, nb), pol(cx, cy, R + 20, nb - 6), pol(cx, cy, R + 20, nb + 6)], TXT)
    c.text(cx, cy + 6, f"{p:.1f}", 54, TXT, anchor="ms")
    code = tendency_code(d["press_series3h"])
    tc = state_col(lvl) if lvl else SOFT
    s = f"{'+' if dp >= 0 else '−'}{abs(dp):.1f}/3h"
    sw_ = c.tw(s, 20)
    tendency_glyph(c, cx - (sw_ + 34) / 2, cy + 22, code, 22, 14, tc)
    c.text(cx - (sw_ + 34) / 2 + 32, cy + 38, s, 20, tc)
    c.text(cx, cy + 62, f"a={code}  {tendency_word(dp)}", 14, LABEL, anchor="ms")
    yy = y + 294
    c.caps(x + 22, yy, "max", 12)
    c.text(x + 66, yy, f"{d['p_max']:.1f} @{d['p_max_t']}", 16, SOFT)
    c.caps(x + 22, yy + 22, "min", 12)
    c.text(x + 66, yy + 22, f"{d['p_min']:.1f} @{d['p_min_t']}", 16, SOFT)
    c.caps(x + 22, yy + 48, "outlook", 12)
    c.caps(x + w - 20, yy + 48, "derived, Zambretti", 10, DIM, anchor="r", bold=False)
    c.text(x + 22, yy + 68, d["outlook"], 17, SOFT)


# ---------------------------------------------------------------- meteogram
def meteogram(c, x, y, w, h, d):
    card(c, x, y, w, h, "Meteogram  ·  last 24 h", "time local · now at the right")
    x0, x1 = x + 186, x + w - 300
    now = d["now_min"]
    t0 = now - 24 * 60

    def tx(m):
        return x0 + (m - t0) / (24 * 60) * (x1 - x0)

    panels = {"T": (y + 50, y + 126), "P": (y + 136, y + 180), "B": (y + 186, y + 226), "W": (y + 228, y + 266),
              "R": (y + 274, y + 298)}
    # time grid (every 3 h)
    first = (t0 // 180 + 1) * 180
    for m in range(first, now + 1, 180):
        X = tx(m)
        c.line([(X, y + 50), (X, y + 302)], GRID, width=1, round_cap=False)
        c.text(X, y + h - 6, f"{(m // 60) % 24:02d}", 13, DIM, anchor="ms")
    c.line([(x1, y + 48), (x1, y + 304)], SOFT, width=1.5, round_cap=False)
    c.text(x1, y + h - 6, "now", 13, SOFT, anchor="ms", bold=True)
    for key, (a, b) in panels.items():
        c.line([(x0, b), (x1, b)], (44, 52, 68), width=1, round_cap=False)

    def series_x(n):
        return [tx(t0 + 24 * 60 * i / (n - 1)) for i in range(n)]

    # panel T/Td: axis snapped to 5 °C
    T, Td = d["hist_temp"], d["hist_dew"]
    a, b = panels["T"]
    lo = 5 * math.floor(min(Td) / 5)
    hi = 5 * math.ceil(max(T) / 5)

    def yT(v):
        return b - (v - lo) / (hi - lo) * (b - a)

    for v in range(lo, hi + 1, 5):
        if v in (lo, hi):
            c.text(x0 - 8, yT(v), f"{v}", 12, DIM, anchor="ra" if v == hi else "rd")
        if lo < v < hi:
            c.line([(x0, yT(v)), (x1, yT(v))], (30, 37, 50), width=1, round_cap=False)
    xs = series_x(len(T))
    td_pts = [(xs[i], yT(v)) for i, v in enumerate(Td)]
    for i in range(0, len(td_pts) - 1, 2):
        c.line(td_pts[i:i + 2], TD_LINE, width=2)
    c.line([(xs[i], yT(v)) for i, v in enumerate(T)], T_LINE, width=3)
    for idx in (T.index(max(T)), T.index(min(T))):
        c.circle(xs[idx], yT(T[idx]), 4.5, fill=TXT)
    _plabel(c, x, a, "T / Td", "°C", T_LINE, TD_LINE)
    _psum(c, x1, a, [(f"{T[-1]:.1f}", T_LINE), (f"{Td[-1]:.1f}", TD_LINE)],
          f"max {d['hi']:.1f} @{d['hi_t']}   min {d['lo']:.1f} @{d['lo_t']}")
    # panel P: axis snapped to 5 hPa
    P = d["hist_press"]
    a, b = panels["P"]
    lo = 5 * math.floor(min(P) / 5)
    hi = max(lo + 10, 5 * math.ceil(max(P) / 5))

    def yP(v):
        return b - (v - lo) / (hi - lo) * (b - a)

    for v in (lo, hi):
        c.text(x0 - 8, yP(v), f"{v}", 12, DIM, anchor="ra" if v == hi else "rd")
    xs = series_x(len(P))
    c.line([(xs[i], yP(v)) for i, v in enumerate(P)], P_LINE, width=3)
    _plabel(c, x, a, "Pressure", "hPa MSL", P_LINE)
    dp = d["press"] - d["press_3h"]
    code = tendency_code(d["press_series3h"])
    sx = _psum(c, x1, a, [(f"{P[-1]:.1f}", P_LINE)], None)
    tendency_glyph(c, sx + 12, a + 4, code, 18, 12, SOFT)
    c.text(sx + 38, a + 16, f"a={code}  {'+' if dp >= 0 else '−'}{abs(dp):.1f}/3h", 16,
           AMBER if dp <= -3.6 else SOFT)
    c.text(x1 + 24, a + 38, f"{tendency_word(dp)}", 14, LABEL)
    # barbs, hourly (kt)
    a, b = panels["B"]
    wind, gust, dirs = d["hist_wind"], d["hist_gust"], d["hist_dir"]
    n = len(wind)
    for i in range(n):
        X = tx(t0 + 60 * (i + 0.5))
        barb(c, X, (a + b) / 2, dirs[i], kt(wind[i]), 23, SOFT, width=1.7, calm_r=4)
    _plabel(c, x, a + 6, "Barbs", "kt, hourly")
    # wind speed / gust (fixed 0..100 km/h axis with the limit lines)
    a, b = panels["W"]
    top = 100 if max(gust) > 50 else 50

    def yW(v):
        return b - min(v, top) / top * (b - a)

    step = (x1 - x0) / n
    for i in range(n):
        X = x0 + i * step
        lv = gust_level(gust[i])
        c.rect(X + 2, yW(gust[i]), step - 4, b - yW(gust[i]), mix(state_col(lv) if lv else (120, 132, 156), CARD, 0.55),
               r=1.5)
    c.line([(x0 + (i + 0.5) * step, yW(v)) for i, v in enumerate(wind)], TXT, width=2.5)
    for lim, col in ((WARN_KMH, AMBER), (ALARM_KMH, RED)):
        if lim <= top:
            for xx in range(int(x0), int(x1), 14):
                c.line([(xx, yW(lim)), (xx + 7, yW(lim))], mix(col, CARD, 0.3), width=1.2, round_cap=False)
    c.text(x0 - 8, yW(top), f"{top}", 12, DIM, anchor="ra")
    c.text(x0 - 8, b, "0", 12, DIM, anchor="rd")
    _plabel(c, x, a, "Wind", "km/h")
    gi = gust.index(max(gust))
    _psum(c, x1, a - 6, [(f"{d['wind']:.0f}", TXT), (f"G{d['gust']:.0f}", state_col(gust_level(d['gust'])))],
          f"max G {max(gust):.0f} @{_hm(t0 + 60 * gi + 30)}  ·  bars = 10-min gust")
    # rain bars + lightning ticks
    a, b = panels["R"]
    rr = d["rain_hourly"]
    rmax = 10 if max(rr) <= 10 else 25 if max(rr) <= 25 else 50
    for i, v in enumerate(rr):
        if v <= 0:
            continue
        hh = max(2, (b - a) * min(v, rmax) / rmax)
        band = rain_band(v)
        heavy = v >= 7.7
        c.rect(x0 + i * step + 2, b - hh, step - 4, hh, AMBER if heavy else RAIN, r=1.5)
    for ago, km in d["strikes"]:
        X = tx(now - ago)
        c.line([(X, a - 2), (X, a + 6)], RED if km < 10 else AMBER if km < 20 else BOLT, width=1.5, round_cap=False)
    c.text(x0 - 8, a, f"{rmax}", 12, DIM, anchor="ra")
    _plabel(c, x, a, "Rain", "mm/h · LTG ticks")
    _psum(c, x1, a - 6, [(f"{sum(rr):.1f}", RAIN)], "mm in 24 h  ·  " + (f"{len(d['strikes'])} strikes" if d["strikes"]
                                                                          else "no strikes"))


def _hm(m):
    m %= 24 * 60
    return f"{int(m) // 60:02d}:{int(m) % 60:02d}"


def _plabel(c, x, y, name, unit, *swatches):
    w = c.text(x + 22, y + 14, name, 14, SOFT, bold=True)
    c.text(x + 22 + w + 6, y + 14, unit, 11, DIM)
    for i, col in enumerate(swatches):
        c.line([(x + 22 + i * 26, y + 30), (x + 40 + i * 26, y + 30)], col, width=3 - i)


def _psum(c, x1, y, vals, sub):
    sx = x1 + 24
    for s, col in vals:
        sx += c.text(sx, y + 22, s, 24, col) + 14
    if sub:
        c.text(x1 + 24, y + 42, sub, 13, LABEL)
    return sx


# ---------------------------------------------------------------- bottom row
def obs_table(c, x, y, w, h, d):
    card(c, x, y, w, h, "Observations  ·  hourly, newest first")
    cols = (("TIME", 0, "l"), ("WIND", 66, "l"), ("T", 236, "r"), ("Td", 300, "r"), ("RH", 352, "r"), ("QNH", 436, "r"),
            ("3h", 504, "r"), ("RAIN", 572, "r"), ("UV", 616, "r"), ("SOL", 680, "r"))
    x0 = x + 24
    for name, off, al in cols:
        mono(c, x0 + off, y + 62, name, 14, DIM, anchor="ls" if al == "l" else "rs")
    c.line([(x0, y + 70), (x + w - 24, y + 70)], GRID, width=1, round_cap=False)
    for r, row in enumerate(d["obs_rows"]):
        yy = y + 94 + r * 22
        for (name, off, al), val in zip(cols, row):
            col = SOFT if r else TXT
            if isinstance(val, tuple):
                val, lvl = val
                col = state_col(lvl) if lvl else col
            mono(c, x0 + off, yy, val, 17, col, anchor="ls" if al == "l" else "rs", bold=(r == 0))


def forecast_card(c, x, y, w, h, d):
    card(c, x, y, w, h, "Forecast", "Open-Meteo · model")
    cols = d["fc"][1:]
    cw = (w - 28) / len(cols)
    for i, (day, kind, hi, lo, pp) in enumerate(cols):
        cx = x + 14 + cw * (i + 0.5)
        c.caps(cx, y + 62, day, 13, SOFT, anchor="m")
        icon(c, kind, cx, y + 98, 46)
        c.text(cx, y + 150, f"{hi}°", 24, TXT, anchor="ms")
        c.text(cx, y + 172, f"{lo}°", 17, LABEL, anchor="ms")
        c.text(cx, y + h - 6, f"{pp}%", 13, RAIN if pp >= 50 else LABEL, anchor="ms")


def rain_card(c, x, y, w, h, d):
    rate = d["rain_rate"]
    _, word, _ = rain_band(rate)
    lvl = 2 if rate >= 50 else 1 if rate >= 7.7 else 0
    card(c, x, y, w, h, "Rain", "mm", level=lvl)
    c.value(x + 22, y + 104, f"{d['rain_today']:.1f}", "today", 54, usize=15)
    c.caps(x + 22, y + 134, "rate", 11)
    c.text(x + 62, y + 136, f"{rate:.1f} mm/h  {word.lower()}", 17, state_col(lvl) if lvl else SOFT)
    for i, (lab, v) in enumerate((("yday", d["rain_yday"]), ("month", d["rain_month"]), ("year", d["rain_year"]))):
        xx = x + 22 + i * 64
        c.caps(xx, y + 162, lab, 10)
        c.text(xx, y + 182, f"{v:.1f}" if v < 100 else f"{v:.0f}", 16, SOFT)


def sky_card(c, x, y, w, h, d):
    card(c, x, y, w, h, "Sun · UV · moon")
    col, word = uv_band(d["uv"])
    c.text(x + 22, y + 98, f"{d['uv']:.0f}", 50, TXT)
    pill(c, x + 22 + c.tw(f"{d['uv']:.0f}", 50) + 10, y + 82, f"UV {word.upper()}", 12, (14, 18, 26), col, pad=9, h=22)
    c.text(x + 22, y + 128, f"{d['solar']:.0f} W/m²  solar", 16, SOFT)
    c.text(x + 22, y + 156, f"↑ {_hm(d['sunrise'])}   ↓ {_hm(d['sunset'])}", 16, SOFT)
    left = d["sunset"] - d["now_min"]
    c.text(x + 22, y + 180, f"day left {left // 60} h {left % 60:02d}", 13, LABEL)
    moon(c, x + w - 38, y + 82, 18, d["moon_lit"], d["moon_waxing"])
    c.text(x + w - 38, y + 122, f"{d['moon_lit'] * 100:.0f}%", 14, MOON, anchor="ms")


def lightning_card(c, x, y, w, h, d):
    st = d["strikes"]
    near = min((km for _, km in st), default=None)
    lvl = 2 if st and near < 10 and d["last_ago"] <= 15 else 1 if st and near < 20 else 0
    card(c, x, y, w, h, "Lightning", "3 h", level=lvl)
    c.text(x + 22, y + 104, f"{len(st)}", 54, state_col(lvl) if lvl else SOFT)
    c.text(x + 22 + c.tw(f"{len(st)}", 54) + 8, y + 104, "strikes", 15, LABEL)
    c.caps(x + 22, y + 134, "last", 11)
    c.text(x + 62, y + 136, f"{d['last_km']:.0f} km", 17, state_col(lvl) if lvl else SOFT)
    c.text(x + w - 20, y + 136, d["last_ago_s"], 13, LABEL, anchor="rs")
    # distance strip: strikes by distance only (no bearing), newest brightest
    bx, bw, by = x + 22, w - 44, y + 168
    c.rect(bx, by, bw, 8, TRACK, r=4)
    c.rect(bx, by, bw * 10 / 40, 8, mix(RED, CARD, 0.6), r=4)
    c.rect(bx + bw * 10 / 40, by, bw * 10 / 40, 8, mix(AMBER, CARD, 0.7), r=0)
    for ago, km in st:
        c.circle(bx + bw * min(km, 40) / 40, by + 4, 3.2, fill=mix(BOLT, CARD, min(0.8, ago / 200)))
    for km in (0, 10, 20, 40):
        c.text(bx + bw * km / 40, by + 24, f"{km}", 10, DIM, anchor="ms")


def quality_line(c, d):
    q = d["quality"]
    c.text(32, 1066, q, 14, DIM)


def page(d, path):
    c = C()
    header(c, d)
    m, g = 32, 20
    ya, ha = 124, 368
    xs = m
    for fn, wd in ((temp_card, 392), (wind_card, 720), (plot_card, 330), (baro_card, 1856 - 392 - 720 - 330 - 3 * g)):
        fn(c, xs, ya, wd, ha, d)
        xs += wd + g
    yb = ya + ha + g
    meteogram(c, m, yb, 1856, 322, d)
    yc = yb + 322 + g
    hc = 1044 - yc
    xs = m
    for fn, wd in ((obs_table, 724), (forecast_card, 380), (rain_card, 226), (sky_card, 226),
                   (lightning_card, 1856 - 724 - 380 - 226 - 226 - 4 * g)):
        fn(c, xs, yc, wd, hc, d)
        xs += wd + g
    quality_line(c, d)
    c.save(path)
    print("wrote", path)


# ---------------------------------------------------------------- data
def _diurnal(m, lo, lo_t, hi, hi_t):
    """Temperature at minute m (0 = today 00:00, negative = yesterday): half-cosines between min and max."""
    m = m % 1440
    if lo_t <= m <= hi_t:
        f = (m - lo_t) / (hi_t - lo_t)
        return lo + (hi - lo) * (1 - math.cos(math.pi * f)) / 2
    span = 1440 - (hi_t - lo_t)
    f = ((m - hi_t) % 1440) / span
    return hi - (hi - lo) * (1 - math.cos(math.pi * f)) / 2


def enrich(d, storm):
    now = d["now_min"]
    t0 = now - 1440
    ms = [t0 + 30 * i for i in range(49)][1:]          # 48 half-hour points ending now
    lo_t, hi_t = 5 * 60 + 41, 13 * 60 + 52
    T = []
    for m in ms:
        v = _diurnal(m, d["lo"], lo_t, d["hi"], hi_t) + 0.25 * math.sin(m / 47)
        T.append(v)
    if storm:
        T = [v if m < now - 60 else v - (v - d["temp"]) * min(1, (m - (now - 60)) / 50) for v, m in zip(T, ms)]
    else:
        T[-1] = d["temp"]
        T[-2] = (T[-2] + d["temp"]) / 2 + 0.4
    d["hist_temp"] = T
    d["hist_dew"] = [min(t - 0.6, d["dew"] - 1.2 + 0.8 * math.sin(m / 160) + (1.6 if storm and m > now - 60 else 0))
                     for t, m in zip(T, ms)]
    d["hist_dew"][-1] = d["dew"]
    if storm:
        P = [1012.6 - 3.0 * (i / 47) - (7.4 * ((m - (now - 180)) / 180) ** 1.5 if m > now - 180 else 0)
             for i, m in enumerate(ms)]
    else:
        P = [1018.6 - 2.2 * (i / 47) ** 1.3 + 0.12 * math.sin(i / 3) for i in range(48)]
    hm = [t0 + 60 * i + 30 for i in range(24)]          # hourly bin centres
    if storm:
        wind = [6 + 5 * math.sin(math.pi * ((m % 1440) - 360) / 900) if m < now - 180 else
                10 + 40 * ((m - (now - 180)) / 180) ** 1.4 for m in hm]
        gust = [w * 1.6 + 4 for w in wind]
    else:
        wind = [max(6, 3 + 9 * math.sin(math.pi * max(0, (m % 1440) - 480) / 720) * ((m % 1440) < 1200) + 1.5 * math.sin(m / 50))
                for m in hm]
        gust = [w * 1.65 + 3 for w in wind]
    wind[-1], gust[-1] = d["wind"], d["gust"]
    d["hist_wind"], d["hist_gust"] = wind, gust
    rain = [0.0] * 24
    for i, m in enumerate(hm):
        hod = (m % 1440) // 60
        if m > 0 and hod == 6:
            rain[i] = 0.2
        if m > 0 and hod == 7:
            rain[i] = 0.2
    if storm:
        rain[-4:] = [0.6, 3.9, 11.2, 15.5]
    d["rain_hourly"] = rain
    d["hist_press"] = P
    d["wind3s"] = d["wind"] + (9 if storm else 2)
    d["dir3s"] = (d["dir"] + 6) % 360
    P = d["hist_press"]
    P = [p + (d["press"] - P[-1]) for p in P]
    d["hist_press"] = P
    d["press_series3h"] = P[-7:]
    d["press_3h"] = P[-7]
    today = [(p_, d["now_min"] - 24 * 60 + 30 * (i + 1)) for i, p_ in enumerate(P) if d["now_min"] - 24 * 60 + 30 * (i + 1) >= 0]
    pmax, pmin = max(today), min(today)
    d["p_max"], d["p_min"] = pmax[0], pmin[0]
    d["p_max_t"], d["p_min_t"] = _hm(pmax[1]), _hm(pmin[1])
    d["hist_dir"] = [(d["dir"] - (60 if storm else 40) * (1 - i / 23) + 10 * math.sin(i)) % 360 for i in range(24)]
    d["obs"] = d["clock"] + ":10"
    gi = gust.index(max(gust))
    d["gust_max_s"] = f"{max(gust):.0f} @{_hm(hm[gi])}"
    # hourly obs rows, newest first
    rows = []
    for r in range(5):
        i = 23 - r
        j = 47 - 2 * r
        wv, gv = d["hist_wind"][i], d["hist_gust"][i]
        wind = f"{d['hist_dir'][i]:03.0f}/{wv:2.0f}" + (f"G{gv:.0f}" if gv - wv >= 10 * 1.852 else "")
        if r == 0:
            wind = f"{d['dir']:03d}/{d['wind']:2.0f}" + (f"G{d['gust']:.0f}" if d['gust'] - d['wind'] >= 18.5 else "")
        tend = P[j] - P[max(0, j - 6)]
        rain = d["rain_hourly"][i]
        rows.append([_hm(d["now_min"] - 60 * r - (d["now_min"] % 60) * (r > 0) if r else d["now_min"]),
                     (wind, gust_level(gv)), f"{T[j]:.1f}", f"{d['hist_dew'][j]:.1f}",
                     f"{(d['rh'] - r * (3 if not storm else -1)):.0f}", f"{P[j]:.1f}",
                     (f"{'+' if tend >= 0 else '−'}{abs(tend):.1f}", 1 if tend <= -3.6 else 0),
                     (f"{rain:.1f}", 1 if rain >= 7.7 else 0), f"{max(0, d['uv'] - r):.0f}",
                     f"{max(0, d['solar'] - 60 * r):.0f}"])
    d["obs_rows"] = rows
    return d


def calm():
    d = v1.data_calm()
    d = enrich(d, False)
    dp = d["press"] - d["press_3h"]
    d["metar"] = ("XNFD 131427Z AUTO 22508KT 21/13 Q1016 RMK AO2 SLP164 "
                  f"5{tendency_code(d['press_series3h'])}{round(abs(dp) * 10):03d} P0000 T02140128")
    d["quality"] = ("STATION OK  ·  obs 14:27:10, 4 s ago  ·  rapid wind 3 s, obs 1 min  ·  battery 2.61 V  ·  "
                    "RSSI −71 dBm, hub −58 dBm  ·  sensors ok  ·  derived: feels-like, outlook, tendency code a, "
                    "present weather  ·  XNFD is a display ID, not ICAO")
    return d


def storm():
    d = v1.data_storm()
    d = enrich(d, True)
    code = tendency_code(d["press_series3h"])
    dp = d["press"] - d["press_3h"]
    d["metar"] = (f"XNFD 131746Z AUTO 29028G44KT 252V318 +TSRA 14/13 Q0999 RMK AO2 LTG VC SLP987 "
                  f"5{code}{round(abs(dp) * 10):03d} P0061 T01420133")
    d["ww"] = "ts"
    d["alarms"] = [(2, "ALARM gust 10m 81 ≥ 75 · 17:31"), (2, "ALARM lightning 6 km"), (1, "WARN rain 38 mm/h")]
    d["quality"] = ("STATION OK  ·  obs 17:46:10, 3 s ago  ·  rapid wind 3 s, obs 1 min  ·  battery 2.58 V  ·  "
                    "RSSI −74 dBm, hub −58 dBm  ·  sensors ok (rain: haptic sensor near saturation above 100 mm/h)  ·  "
                    "derived: feels-like, outlook, tendency code a, present weather")
    return d


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else HERE
    page(calm(), os.path.join(out, "weather-mockup-pro.png"))
    page(storm(), os.path.join(out, "weather-mockup-pro-storm.png"))
