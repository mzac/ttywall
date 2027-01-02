"""HF propagation (#745, docs/design/new-graphics.md): the graphics page ``graphics: {scene: hfprop}``
(``HfPropScene``) and the picture of an ``hfprop.bands`` pixel box (``box_picture``). The band conditions by day and
night, K index, X-ray class, solar flux, solar wind and Bz, the grey-line map (from the clock alone: there is no
station position), field, noise and MUF, and the VHF phenomena. All feed values come from ``render/hfpropmodel.py``.
Pillow only, no I/O.

The cards are parts: the map is drawn again every five minutes, the header every minute, the rest when the feed
changes."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Callable, Hashable

from PIL import Image

from ttywall.render import hfpropmodel as SM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.worldmap import NIGHT_STEP, TONES_GREYLINE, TONES_GREYLINE_RED, WorldMap
from ttywall.render.transitmodel import zone

Q_COL = ((226, 98, 88), (236, 206, 70), (96, 214, 128))         # the fixed colours of poor, fair, good
Q_WORD = ("Poor", "Fair", "Good")
MHZ = {"80m-40m": "3.5 – 7 MHz", "30m-20m": "10 – 14 MHz", "17m-15m": "18 – 21 MHz", "12m-10m": "24 – 28 MHz"}
K_COL = [(86, 150, 120)] * 4 + [(214, 196, 80), (240, 160, 60), (240, 120, 50), (232, 76, 60), (212, 56, 110),
                                (176, 80, 210)]
K_WORD = ("Quiet", "Quiet", "Quiet", "Unsettled", "Active", "Minor storm", "Moderate storm", "Strong storm",
          "Severe storm", "Extreme storm")
R_WORD = ("No blackout", "Minor blackout", "Moderate blackout", "Strong blackout", "Severe blackout",
          "Extreme blackout")
X_EDGES = (("A  B", 1e-7, 1e-6, (86, 150, 120)), ("C", 1e-6, 1e-5, (150, 190, 96)),
           ("M", 1e-5, 1e-4, (240, 160, 60)), ("X", 1e-4, 3e-3, (232, 76, 60)))
VHF_ROWS = 6
MISSING = "–"


def _g(v: float | None, fmt: str = "g") -> str:
    return MISSING if v is None else format(v, fmt)


def _num_colour(level: str, value: Any) -> tuple:
    if value in (None, ""):
        return wx.UNKNOWN
    return P.level_colour(level) if level in ("warn", "crit") else wx.TXT


def _signed(v: float) -> str:
    return f"{'−' if v < 0 else '+'}{abs(v):.1f}"


def _band_name(name: str) -> str:
    return name.replace("-", " – ")


def k_word(k: float) -> str:
    return f"G{int(k) - 4} storm" if k >= 5 else K_WORD[int(k)]


# ---------------------------------------------------------------- band matrix
def level_bars(c: wx.C, x: float, y: float, h: float, q: int, col: tuple, bg: tuple) -> float:
    """Three rising bars, q + 1 filled: the shape of the condition (poor 1, fair 2, good 3). ``y`` = bottom."""
    bw = h * 0.3
    gap = bw * 0.42
    for i in range(3):
        bh = h * (0.42 + 0.29 * i)
        c.rect(x + i * (bw + gap), y - bh, bw, bh, col if i <= q else wx.mix(col, bg, 0.8), r=bw * 0.22)
    return 3 * bw + 2 * gap


def cond_cell(c: wx.C, x: float, y: float, w: float, h: float, q: int | None, size: float) -> None:
    if q is None:
        c.rect(x, y, w, h, wx.mix(wx.CARD, wx.BG, 0.5), r=12, outline=wx.CARD_EDGE, width=1.5)
        c.text(x + w / 2, y + h / 2 + size * 0.3, MISSING, size * 0.85, wx.UNKNOWN, anchor="ms")
        return
    col = Q_COL[q]
    bg = wx.mix(col, wx.CARD, 0.84)
    c.rect(x, y, w, h, bg, r=12, outline=wx.mix(col, wx.CARD, 0.55), width=1.5)
    bh = min(h * 0.56, size * 1.05)
    pad = size * 0.55
    bars = level_bars(c, x + pad, y + h / 2 + bh / 2, bh, q, col, bg)
    c.text(x + pad + bars + size * 0.5, y + h / 2 + size * 0.36, Q_WORD[q], size, col, bold=True)


def _column_head(c: wx.C, cx: float, y: float, word: str, size: float) -> None:
    wl = c.tw(word.upper(), size, True) + 0.14 * size * (len(word) - 1)
    x = cx - (wl + size * 2.0) / 2
    if word == "Night":
        wx.moon(c, x + size * 0.5, y - size * 0.36, size * 0.52, 0.32, True)
    else:
        wx.icon_sun(c, x + size * 0.5, y - size * 0.36, size * 2.3)
    c.caps(x + size * 2.0, y, word, size, wx.SOFT)


def matrix(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model, page: bool) -> None:
    """Band groups by day and night, in the rectangle (the top is the column heads)."""
    bands = m.bands
    if m.reason or not bands:
        level = "unknown" if m.reason else "info"
        P.sev_glyph(c, x + w / 2, y + h / 2 - 36, 46, level)
        c.text(x + w / 2, y + h / 2 + 24, P.fit(c, (m.reason or "no band conditions").capitalize(), 30, w, True), 30,
               wx.TXT, anchor="ms", bold=True)
        if m.reason:
            c.text(x + w / 2, y + h / 2 + 58, P.fit(c, "no band conditions are shown", 20, w), 20, wx.LABEL,
                   anchor="ms")
        return
    head = 72 if page else 46
    rows = bands[:max(1, min(8, int((h - head) // 30)))]
    pitch = min((h - head) / len(rows), 96 if page else 110)
    ch = pitch - (12 if page else max(4.0, min(10.0, pitch * 0.1)))
    lab = 290 if page else min(190.0, w * 0.34)
    cw = (w - lab - 16) / 2
    xd, xn = x + lab, x + lab + cw + 16
    ws = min(46.0 if page else 34.0, ch * (0.55 if page else 0.5), cw * (0.2 if page else 0.19))
    hs = 22 if page else 17
    for cx, word in ((xd + cw / 2, "Day"), (xn + cw / 2, "Night")):
        _column_head(c, cx, y + head - (22 if page else 14), word, hs)
    for i, (name, day, night) in enumerate(rows):
        ry = y + head + i * pitch
        cy = ry + ch / 2
        label = _band_name(name)
        size = min(42.0 if page else 30.0, ch * 0.62)
        size = min(size, size * (lab - 14) / max(1.0, c.tw(label, size, True)))
        if page and ch >= 70 and name in MHZ:
            c.text(x, cy + 6, label, size, wx.TXT, bold=True)
            c.text(x + 2, cy + 32, MHZ[name], 17, wx.LABEL)
        else:
            c.text(x, cy + size * 0.36, label, size, wx.TXT, bold=True)
        cond_cell(c, xd, ry, cw, ch, day, ws)
        cond_cell(c, xn, ry, cw, ch, night, ws)
    if len(rows) < len(bands):
        c.text(x, y + h - 2, f"+{len(bands) - len(rows)} more band groups", 15, wx.LABEL)


# ---------------------------------------------------------------- scales
def k_scale(c: wx.C, x: float, y: float, w: float, k: float | None, h: float = 20, labels: bool = True,
            warn: float | None = None) -> None:
    seg = w / 10
    for i in range(10):
        on = k is not None and i <= int(k)
        col = K_COL[i] if k is not None else wx.UNKNOWN
        c.rect(x + i * seg + 1.5, y, seg - 3, h, col if on else wx.mix(col, wx.CARD, 0.78), r=4)
        if labels:
            cur = k is not None and i == int(k)
            c.text(x + (i + 0.5) * seg, y + h + 20, str(i), 14, wx.SOFT if cur else wx.DIM, anchor="ms", bold=cur)
            if i >= 5:
                c.text(x + (i + 0.5) * seg, y - 8, f"G{i - 4}", 13, wx.mix(K_COL[i], wx.LABEL, 0.35), anchor="ms",
                       bold=True)
    if k is not None:
        c.rect(x + int(k) * seg - 1.5, y - 3, seg + 3, h + 6, None, r=6, outline=wx.TXT, width=2)
    if warn is not None and labels:
        px = x + warn * seg
        c.line([(px, y - 5), (px, y + h + 5)], wx.AMBER, width=2, round_cap=False)


def _lx(flux: float, x: float, w: float) -> float:
    lo, hi = -7.0, math.log10(3e-3)
    return x + (min(max(math.log10(flux), lo), hi) - lo) / (hi - lo) * w


def xray_scale(c: wx.C, x: float, y: float, w: float, flux: float | None, h: float = 20, labels: bool = True) -> None:
    for name, lo, hi, col in X_EDGES:           # A is clamped into the first segment
        x0, x1 = _lx(lo, x, w), _lx(hi, x, w)
        col = col if flux is not None else wx.UNKNOWN
        c.rect(x0 + 1.5, y, x1 - x0 - 3, h, wx.mix(col, wx.CARD, 0.78), r=4)
        if flux is not None and flux >= lo:
            c.rect(x0 + 1.5, y, max(3.0, min(_lx(flux, x, w), x1) - x0 - 3), h, col, r=4)
        if labels:
            cur = flux is not None and (lo <= flux < hi or (flux < lo and name[0] == "A"))
            c.text((x0 + x1) / 2, y + h + 20, name, 15, wx.SOFT if cur else wx.DIM, anchor="ms", bold=cur)
    if labels:
        for name, f in SM.R_MARKS:
            px = _lx(f, x, w)
            hit = flux is not None and flux >= f
            c.line([(px, y - 6), (px, y + h)], wx.TXT if hit else wx.LABEL, width=1.5, round_cap=False)
            anchor = "rs" if name in ("R2", "R4") else "ls" if name in ("R3", "R5") else "ms"
            ox = -1 if anchor == "rs" else 1 if anchor == "ls" else 0
            c.text(px + ox, y - 10, name, 13, wx.TXT if hit else wx.LABEL, anchor=anchor, bold=True)
    if flux is not None:
        c.rect(_lx(flux, x, w) - 3, y - 5, 6, h + 10, wx.TXT, r=3, outline=wx.CARD, width=1)


# ---------------------------------------------------------------- page cards
def bands_card(c: wx.C, m: SM.Model) -> None:
    P.card(c, 32, 124, 978, 496, "Band conditions", "calculated day / night · no station position, both shown",
           level="unknown" if m.reason else "ok")
    matrix(c, 54, 174 if m.reason else 152, 934, 448 if m.reason else 462, m, page=True)


def k_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "K index", "planetary · 3 h", level="unknown" if m.reason else m.k_level)
    k = m.k
    col = _num_colour(m.k_level, k)
    nw = c.text(x + 24, y + 140, _g(k), 112, col)
    tx = x + 24 + nw + 26
    if k is None:
        c.text(tx, y + 82, "no value", 28, wx.UNKNOWN, bold=True)
    else:
        room = x + w - 14 - tx
        if m.k_level in ("warn", "crit"):
            P.sev_glyph(c, tx + 15, y + 72, 30, m.k_level)
            c.text(tx + 40, y + 82, P.fit(c, k_word(k), 28, room - 40, True), 28, col, bold=True)
        else:
            c.text(tx, y + 82, P.fit(c, k_word(k), 28, room, True), 28, wx.TXT, bold=True)
        c.text(tx, y + 112, K_WORD[int(k)].lower() if k >= 5 else "no storm", 18, wx.SOFT)
        if m.k_night is not None:
            c.text(tx, y + 138, f"night K {m.k_night:g}", 18, wx.LABEL)
    k_scale(c, x + 24, y + 176, w - 48, k, warn=m.warn_kp)


def xray_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "X-ray flux", "class · R scale", level="unknown" if m.reason else m.x_level)
    col = _num_colour(m.x_level, m.flux)
    value = m.xray or MISSING
    size = min(80.0, 80.0 * 186 / max(1.0, c.tw(value, 80)))
    nw = c.text(x + 24, y + 134, value, size, col)
    tx = x + 24 + nw + 22
    room = x + w - 14 - tx
    line = ""
    if m.flux is None:
        c.text(tx, y + 82, "no value", 22, wx.UNKNOWN, bold=True)
    else:
        r = m.r_level
        if r:
            if m.x_level in ("warn", "crit"):
                P.sev_glyph(c, tx + 15, y + 72, 30, m.x_level)
                c.text(tx + 40, y + 84, f"R{r}", 34, col, bold=True)
            else:
                c.text(tx, y + 84, f"R{r}", 34, wx.TXT, bold=True)
            c.text(tx, y + 112, P.fit(c, R_WORD[r], 18, room), 18, wx.SOFT)
        else:
            c.text(tx, y + 82, P.fit(c, R_WORD[0], 22, room, True), 22, wx.TXT, bold=True)
            c.text(tx, y + 112, P.fit(c, "below R1 (M1)", 18, room), 18, wx.SOFT)
        mant, exp = f"{m.flux:.1e}".split("e")
        line = f"{mant}e{int(exp)} W/m²"
    if m.goes_xray:                                 # fresher than the feed's class
        line = f"GOES {m.goes_xray}"
        both = f"{line} · max {m.goes_peak}"        # the highest of six hours, only when it fits whole
        if m.goes_peak and c.tw(both, 18) <= room:
            line = both
    if line:
        c.text(tx, y + 138, P.fit(c, line, 18, room), 18, wx.LABEL)
    xray_scale(c, x + 24, y + 176, w - 48, m.flux)


def _noaa_flux(m: SM.Model) -> str:
    parts = []
    if m.f107 is not None:
        parts.append(f"NOAA {m.f107:g}" + ("" if m.f107_mean90 is None else f" (90 d {m.f107_mean90:g})"))
    if m.f107_forecast:
        parts.append("next 3 d " + " ".join(f"{v:g}" for v in m.f107_forecast))
    return " · ".join(parts)


def sfi_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "Solar flux · sunspots", "10.7 cm", level="unknown" if m.reason else "ok")
    value = _g(m.sfi, ".0f")
    size = min(108.0, 108.0 * 214 / max(1.0, c.tw(value, 108)))
    c.text(x + 24, y + 144, value, size, wx.TXT if m.sfi is not None else wx.UNKNOWN)
    c.caps(x + 26, y + 172, "SFI", 15, wx.LABEL)
    tx, tw, ty = x + 76, 148, y + 162                       # fixed track 60..300 sfu
    c.rect(tx, ty, tw, 8, wx.TRACK, r=4)
    if m.sfi is not None:
        c.rect(tx, ty, max(8, tw * (min(max(m.sfi, 60), 300) - 60) / 240), 8, wx.SUN, r=4)
    for v in (60, 150, 300):
        c.text(tx + (v - 60) / 240 * tw, ty + 28, str(v), 13, wx.DIM, anchor="ms")
    rx = x + 262
    noaa = _noaa_flux(m)                            # its line runs under both halves, so the divider ends above it
    c.line([(rx - 18, y + 58), (rx - 18, y + h - (36 if noaa else 24))], wx.CARD_EDGE, width=1.5, round_cap=False)
    for yy, label, v in ((76, "Sunspots", m.ssn), (160, "A index", m.a)):
        c.caps(rx, y + yy, label, 13, wx.LABEL)
        c.text(rx, y + yy + 50, _g(v, ".0f"), 48, wx.TXT if v is not None else wx.UNKNOWN)
    if noaa:
        c.text(x + 24, y + h - 12, P.fit(c, noaa, 16, w - 48), 16, wx.SOFT)


def wind_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "Solar wind · Bz", "at L1", level="unknown" if m.reason else "ok")
    half = (w - 48 - 24) / 2
    tx, ty = x + 24, y + 150
    bx = tx + half + 24
    mid = bx + half / 2
    c.rect(tx, ty, half, 8, wx.TRACK, r=4)
    c.rect(bx, ty, half, 8, wx.TRACK, r=4)
    for v in (250, 500, 900):
        c.text(tx + (v - 250) / 650 * half, ty + 28, str(v), 13, wx.DIM,
               anchor="ls" if v == 250 else "rs" if v == 900 else "ms")
    c.text(bx, ty + 28, "S −20", 13, wx.DIM)
    c.text(bx + half, ty + 28, "+20 N", 13, wx.DIM, anchor="rs")
    if m.wind is None:
        c.text(tx, y + 118, MISSING, 50, wx.UNKNOWN)
    else:
        c.value(tx, y + 118, f"{m.wind:.0f}", "km/s", 50, usize=18)
        fast = m.wind >= 600
        c.rect(tx, ty, max(8, half * (min(max(m.wind, 250), 900) - 250) / 650), 8, wx.SOFT, r=4)
        c.text(tx, y + 214, "fast stream" if fast else "slow, steady", 18, wx.SOFT if fast else wx.LABEL)
    if m.bz is None:
        c.text(bx, y + 118, MISSING, 50, wx.UNKNOWN)
    else:                                           # centre zero, south (negative) at the left
        south = m.bz < 0
        c.value(bx, y + 118, _signed(m.bz), "nT", 50, usize=18)
        px = mid + max(-20.0, min(20.0, m.bz)) / 20 * half / 2
        c.rect(min(mid, px), ty, max(3, abs(px - mid)), 8, wx.SOFT, r=2)
        c.line([(mid, ty - 5), (mid, ty + 13)], wx.LABEL, width=1.5, round_cap=False)
        c.circle(px, ty + 4, 7, fill=wx.TXT, outline=wx.CARD, width=2)
        a, b = (bx + 2, bx + 15), y + 201 if south else y + 213
        c.poly([(a[0], b), (a[1], b), ((a[0] + a[1]) / 2, y + 213 if south else y + 201)],
               wx.SOFT if south else wx.LABEL)
        c.text(bx + 22, y + 214, "south: couples in" if south else "north: closed", 18,
               wx.SOFT if south else wx.LABEL)


def field_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "Field · noise · MUF", "as reported", level="unknown" if m.reason else "ok")
    rows = (("Geomagnetic field", m.geomag.title(), None), ("Signal noise", m.noise.replace("-", " – "), None),
            ("MUF", "" if m.muf is None else f"{m.muf:g}", "MHz"), ("foF2", "" if m.fof2 is None else f"{m.fof2:g}", "MHz"))
    yy = y + 56
    for label, value, unit in rows:                 # the card keeps a wide margin under its last line
        c.caps(x + 24, yy + 12, label, 13, wx.LABEL)
        if not value:
            c.text(x + 24, yy + 44, MISSING if m.reason else "not reported", 22, wx.DIM)     # no data: nothing is known
        else:
            c.value(x + 24, yy + 47, P.fit(c, value, 32, w - 100), unit, 32, usize=18)
        yy += 62
    c.line([(x + 24, yy + 4), (x + w - 24, yy + 4)], wx.CARD_EDGE, width=1.5, round_cap=False)
    for cx, label, v in ((x + 24, "Protons", m.protons), (x + 24 + (w - 48) / 2, "Electrons", m.electrons)):
        c.caps(cx, yy + 28, label, 13, wx.LABEL)
        c.text(cx, yy + 56, _g(v), 22, wx.SOFT if v is not None else wx.UNKNOWN)
    if m.drap_mhz is not None:
        words = (f"D-RAP: absorption up to {m.drap_mhz:g} MHz" if m.drap_mhz > 0 else "D-RAP: no absorption")
        c.text(x + 24, y + h - 12, P.fit(c, words, 16, w - 48), 16, wx.SOFT)


def vhf_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model) -> None:
    P.card(c, x, y, w, h, "VHF phenomena", "calculated", level="unknown" if m.reason else "ok")
    if not m.vhf:
        c.text(x + 24, y + 90, P.fit(c, m.reason or "not reported", 22, w - 48), 22, wx.DIM)
        return
    rows = list(m.vhf)
    hidden = 0
    if len(rows) > VHF_ROWS:                        # open ones first, so that none of them is cut off
        rows = sorted(rows, key=lambda r: not r.open)
        rows, hidden = rows[:VHF_ROWS - 1], len(rows) - VHF_ROWS + 1
    yy = y + 58
    pitch = (h - 58 - 14) / max(5, len(rows) + bool(hidden))
    for i, r in enumerate(rows):
        cy = yy + pitch / 2
        if r.open:
            c.circle(x + 36, cy, 10, fill=P.CYAN)
            c.circle(x + 36, cy, 4, fill=wx.CARD)
        else:
            c.circle(x + 36, cy, 9, outline=wx.DIM, width=2)
        state = P.fit(c, r.state, 20, w * 0.42, r.open)
        sw = c.tw(state, 20, r.open)
        room = w - 60 - 24 - sw - 12
        c.text(x + 60, cy - 2, P.fit(c, r.name, 22, room, r.open), 22, wx.TXT if r.open else wx.SOFT, bold=r.open)
        c.text(x + 60, cy + min(20, pitch / 2 - 6), P.fit(c, r.location, 15, room), 15, wx.LABEL)
        c.text(x + w - 24, cy + 7, state, 20, P.CYAN if r.open else wx.LABEL, anchor="rs", bold=r.open)
        yy += pitch
        if i < len(rows) - 1:
            c.line([(x + 24, yy), (x + w - 24, yy)], wx.CARD_EDGE, width=1, round_cap=False)
    if hidden:
        c.text(x + 24, yy + pitch / 2, f"+{hidden} more", 15, wx.LABEL)


def map_card(c: wx.C, x: float, y: float, w: float, h: float, m: SM.Model, when: int,
             night: bool = False) -> None:
    """``when``: the start of the five minute step the shading is for (epoch seconds). ``night``: the red look (#799)."""
    tones = TONES_GREYLINE_RED if night else TONES_GREYLINE
    utc = datetime.fromtimestamp(when, timezone.utc)
    P.card(c, x, y, w, h, "Grey line", f"computed from the clock · {utc:%H:%M} UTC · no station position")
    mx, my, mw, mh = x + 22, y + 48, w - 44, h - 62
    wm = WorldMap(c, mx, my, mw, mh, lat_top=76, lat_bot=-56)
    wm.base(when, tones=tones)
    wm.sun_mark()
    sx, sy = wm.xy(*wm.sun)                          # type: ignore[misc]
    sx = min(max(sx, mx + 24), mx + mw - 24)
    r = m.r_level
    flare = bool(r) and m.x_level in ("warn", "crit")           # a flare's absorption is on the sunlit side
    words = f"R{r} · sunlit side absorbs HF" if flare else "sub-solar point"
    tw = P.badge_width(c, words, 14) if flare else c.tw(words, 14)
    left = sx + 30 + tw > mx + mw - 6
    if flare:
        P.badge(c, sx - 30 if left else sx + 30, sy, m.x_level, words, 14, anchor="r" if left else "l")
    else:
        c.text(sx - 26 if left else sx + 26, sy + 5, words, 14, wx.TXT, anchor="rs" if left else "ls")
    legend = (("day", tones.day, None), ("twilight = grey line", tones.twilight, 0),
              ("night", tones.night, None))
    lh = 34
    lw = 12 + sum(34 + c.tw(word, 14) + 18 for word, _, _ in legend)
    lx0, ly0 = mx + 10, my + mh - lh - 10
    c.rect(lx0, ly0, lw, lh, wx.BG, r=8, outline=wx.CARD_EDGE, width=1)
    xx = lx0 + 12
    for word, (sea, land), lines in legend:
        c.rect(xx, ly0 + 8, 28, 18, sea)
        c.rect(xx + 14, ly0 + 8, 14, 18, land)
        if lines is None:
            c.rect(xx, ly0 + 8, 28, 18, None, r=1, outline=tones.coast, width=1)
        else:                                        # the two edges of the band, as on the map
            for px, col in ((xx + 1, tones.lines[0]), (xx + 27, tones.lines[1])):  # type: ignore[index]
                c.line([(px, ly0 + 8), (px, ly0 + 26)], col, width=2.5, round_cap=False)
        xx += 34 + c.text(xx + 34, ly0 + 22, word, 14, wx.SOFT) + 18


# ---------------------------------------------------------------- words
def _strip(m: SM.Model) -> str:
    if m.reason:
        return m.reason.upper()
    parts = [f"{label} {v:g}" for label, v in (("SFI", m.sfi), ("SSN", m.ssn), ("A", m.a), ("K", m.k)) if v is not None]
    if m.xray:
        parts.append(f"XRAY {m.xray}")
    if m.wind is not None:
        parts.append(f"SW {m.wind:.0f} km/s")
    if m.bz is not None:
        parts.append(f"BZ {_signed(m.bz)} nT")
    if m.geomag:
        parts.append(f"GEOMAG {m.geomag}")
    if m.noise:
        parts.append(f"NOISE {m.noise}")
    return "  ".join(parts)


def _alarms(m: SM.Model) -> list[tuple[str, str]]:
    if m.reason:
        return [("unknown", m.reason)]
    out = []
    if m.x_level in ("warn", "crit"):
        out.append((m.x_level, f"X-ray {m.xray}" + (f" · R{m.r_level} blackout" if m.r_level else "")))
    if m.k_level in ("warn", "crit") and m.k is not None:
        out.append((m.k_level, f"K {m.k:g}" + (f" · {k_word(m.k)}" if m.k >= 5 else "")))
    out.sort(key=lambda a: a[0] != "crit")
    if m.old_hours is not None:
        out.append(("unknown", f"feed {_age(m.old_hours)} old"))
    return out


def _age(hours: int) -> str:
    return f"{hours} h" if hours < 48 else f"{hours // 24} d"


def footer_text(m: SM.Model) -> str:
    limits = [f"{word} {what}{v}" for word, what, v in (
        ("warn", "K ", None if m.warn_kp is None else f"{m.warn_kp:g}"),
        ("crit", "K ", None if m.crit_kp is None else f"{m.crit_kp:g}"),
        ("warn", "", m.warn_xray or None), ("crit", "", m.crit_xray or None)) if v is not None]
    mid = "" if m.reason else (f"K and X-ray limits: {', '.join(limits)} (options)  ·  " if limits
                               else "no K or X-ray limit set  ·  ")
    swpc = m.f107 is not None or m.f107_forecast or m.goes_xray or m.drap_mhz is not None
    return (f"Band conditions and solar data: HAMQSL.com (N0NBH), polled hourly  ·  "
            f"{'flux, X-ray and D-RAP: NOAA SWPC  ·  ' if swpc else ''}{mid}"
            f"grey line from the clock, no location, no callsign")


class HfPropScene(P.PartsScene):
    """``graphics: {scene: hfprop, source, title, ...}`` (``core/hfpropopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format = title, tz, hour_format

    def model(self, view: Any, t: float) -> tuple[SM.Model, str, str, str, int]:
        now = datetime.fromtimestamp(t, zone(self.tz))
        return (SM.model(view, t), P.clock_label(now, self.hour_format), now.strftime("%A"),
                f"{now.day} {now.strftime('%B %Y')}", int(t // NIGHT_STEP) * NIGHT_STEP)

    def parts(self, model: tuple[SM.Model, str, str, str, int]
              ) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        m, clock, weekday, date, step = model
        if m.reason:
            word, info = m.reason, ""
        else:
            word = "Old feed" if m.old_hours is not None else ""
            info = "HAMQSL feed" + (f" · updated {m.updated}" if m.updated else "")
        head = (self.title or "HF propagation", clock, weekday, date, word, info, _strip(m), tuple(_alarms(m)))

        def draw_head(c: wx.C) -> None:
            P.header(c, head[0], clock, weekday, date, live=not word, live_word=word, info=info, strip=head[6],
                     alarms=head[7])

        def card(name: str, rect: tuple[int, int, int, int], key: Hashable, draw: Callable):
            return name, rect, key, lambda c: draw(c, *rect, m)

        xr, cw = 1026, 423
        x2 = xr + cw + 16
        r = m.r_level if m.x_level in ("warn", "crit") else 0
        return [
            ("head", (0, 0, 1920, 112), head, draw_head),
            ("bands", (32, 124, 978, 496), (m.reason, m.bands), lambda c: bands_card(c, m)),
            card("k", (xr, 124, cw, 240), (m.reason, m.k, m.k_night, m.k_level, m.warn_kp), k_card),
            card("xray", (x2, 124, cw, 240), (m.reason, m.xray, m.flux, m.x_level, m.goes_xray, m.goes_peak), xray_card),
            card("sfi", (xr, 380, cw, 240), (m.reason, m.sfi, m.ssn, m.a, m.f107, m.f107_mean90, m.f107_forecast),
                 sfi_card),
            card("wind", (x2, 380, cw, 240), (m.reason, m.wind, m.bz), wind_card),
            ("map", (32, 636, 978, 404), (step, r, m.x_level if r else "", self.night),
             lambda c: map_card(c, 32, 636, 978, 404, m, step, self.night)),
            card("field", (xr, 636, cw, 404),
                 (m.reason, m.geomag, m.noise, m.muf, m.fof2, m.protons, m.electrons, m.drap_mhz), field_card),
            card("vhf", (x2, 636, cw, 404), (m.reason, m.vhf), vhf_card),
            ("foot", (0, 1046, 1920, 34), footer_text(m), lambda c: P.footer(c, footer_text(m))),
        ]


# ---------------------------------------------------------------- the box
def _box_value(c: wx.C, x: float, y: float, w: float, label: str, value: str, size: float, level: str, word: str,
               sub: str) -> None:
    """Caps label, a big value and two words beside it (with the state mark at warn and crit)."""
    c.caps(x, y + 16, label, 14, wx.LABEL)
    col = _num_colour(level, None if value == MISSING else value)
    size = min(size, size * w * 0.6 / max(1.0, c.tw(value, size)))
    nw = c.text(x, y + 26 + size * 0.75, value, size, col)
    tx = x + nw + 16
    base = y + 26 + size * 0.75
    if level in ("warn", "crit"):
        P.sev_glyph(c, tx + 11, base - 38, 22, level)
        c.text(tx + 28, base - 30, P.fit(c, word, 24, x + w - tx - 28, True), 24, col, bold=True)
    else:
        c.text(tx, base - 30, P.fit(c, word, 24, x + w - tx, True), 24, wx.TXT, bold=True)
    c.text(tx, base - 2, P.fit(c, sub, 18, x + w - tx), 18, wx.SOFT)


def _box_k(c: wx.C, x: float, y: float, w: float, m: SM.Model) -> None:
    word = "no value" if m.k is None else k_word(m.k)
    _box_value(c, x, y, w, "K index", _g(m.k), 84, m.k_level, word, "" if m.a is None else f"A index {m.a:g}")
    k_scale(c, x, y + 100, w, m.k, h=16, labels=False)


def _box_xray(c: wx.C, x: float, y: float, w: float, m: SM.Model) -> None:
    word = "no value" if m.flux is None else f"R{m.r_level}" if m.r_level else "No"
    _box_value(c, x, y, w, "X-ray", m.xray or MISSING, 68, m.x_level, word, "" if m.flux is None else "blackout")
    xray_scale(c, x, y + 92, w, m.flux, h=16, labels=False)


def _box_numbers(c: wx.C, x: float, y: float, w: float, m: SM.Model) -> None:
    for i, (label, v) in enumerate((("SFI", m.sfi), ("SSN", m.ssn), ("Wind km/s", m.wind))):
        cx = x + i * w / 3
        c.caps(cx, y, label, 13, wx.LABEL)
        c.text(cx, y + 44, _g(v, ".0f"), 36, wx.TXT if v is not None else wx.UNKNOWN)


def _box_line(c: wx.C, x: float, y: float, w: float, m: SM.Model) -> None:
    line = " · ".join(p for p in ("" if m.bz is None else f"Bz {_signed(m.bz)} nT", m.geomag.title(),
                                  f"noise {m.noise}" if m.noise else "") if p)
    size = max(12.0, min(16.0, 16.0 * 0.97 * w / max(1.0, c.tw(line, 16))))       # font sizes are whole pixels
    c.text(x, y, P.fit(c, line, size, w), size, wx.LABEL)


def box_picture(m: SM.Model, w: int, h: int) -> Image.Image:
    """The picture of an ``hfprop.bands`` box of ``w`` x ``h`` pixels. The design is 960 x 540: the matrix left, K,
    X-ray and three numbers right; a tall box puts them below the matrix, a small one is the matrix alone."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 270))
    if h > w * 1.1:                                     # a tall box: size the text by a tall design
        scale = max(scale, min(w / 620, h / 860))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    levels = [m.k_level, m.x_level, "unknown" if m.reason or m.old_hours is not None else "ok"]
    P.card(c, 4, 4, rw - 8, rh - 8, level=P.worst(levels))
    top = 58.0 if rh >= 320 else 6.0
    if top > 10:
        used = 24.0
        if m.old_hours is not None:
            used += P.badge(c, rw - 24, 31, "unknown", f"Feed {_age(m.old_hours)} old", 13, anchor="r",
                            solid=False) + 16
        elif not m.reason and m.updated and rw >= 620:
            used += c.caps(rw - 24, 38, f"updated {m.updated}", 13, wx.DIM, anchor="r", bold=False) + 16
        if rw - used - 24 > 220:
            c.caps(24, 38, "HF propagation", 17, wx.SOFT)
    if m.reason:
        matrix(c, 24, top, rw - 48, rh - top - 12, m, page=False)
        return c.done(w, h)
    side = rw >= 880 and rh >= 500 and rw >= rh * 1.25
    below = not side and rh >= max(560.0, rw * 0.8) and rw >= 420
    if side:
        x = rw - 324
        matrix(c, 24, top + 6, x - 64, rh - top - 30, m, page=False)
        c.line([(x - 14, top + 14), (x - 14, rh - 24)], wx.CARD_EDGE, width=1.5, round_cap=False)
        sw = rw - x - 24
        _box_k(c, x, top + 10, sw, m)
        _box_xray(c, x, top + 178, sw, m)
        _box_numbers(c, x, top + 352, sw, m)
        if top + 430 <= rh - 14:
            _box_line(c, x, top + 430, sw, m)
    elif below:
        mh = min(rh - top - 210, 46 + 110 * max(1, len(m.bands)))
        matrix(c, 24, top + 6, rw - 48, mh, m, page=False)
        yy = top + 6 + mh + 22
        if rw >= 560:
            half = (rw - 80) / 2
            _box_k(c, 24, yy, half, m)
            _box_xray(c, 56 + half, yy, half, m)
            if yy + 270 <= rh:
                _box_numbers(c, 24, yy + 180, rw - 48, m)
                _box_line(c, 24, yy + 258, rw - 48, m)
        else:
            half = (rw - 64) / 2
            for i, (label, value, level) in enumerate((("K index", _g(m.k), m.k_level),
                                                       ("X-ray", m.xray or MISSING, m.x_level))):
                x = 24 + i * (half + 16)
                c.caps(x, yy + 16, label, 14, wx.LABEL)
                c.text(x, yy + 86, P.fit(c, value, 64, half - 36), 64, _num_colour(level, value))
                if level in ("warn", "crit"):
                    P.sev_glyph(c, x + half - 20, yy + 66, 28, level)
    else:
        # the matrix alone; a K or X-ray problem (and an old feed, without a header to say it) on one line under it,
        # unless that would cost a band group
        shown = ("warn", "crit") if top > 10 else ("warn", "crit", "unknown")
        alarm = [(lv, t) for lv, t in _alarms(m) if lv in shown]
        foot = 40.0 if alarm and (rh - top - 12 - 40 - 46) // 30 >= len(m.bands) else 0.0
        matrix(c, 24, top, rw - 48, rh - top - 12 - foot, m, page=False)
        if foot:
            x = 24.0
            for level, words in alarm:
                if x + P.badge_width(c, words, 14) > rw - 20:
                    break
                x += P.badge(c, x, rh - 28, level, words, 14) + 10
    return c.done(w, h)
