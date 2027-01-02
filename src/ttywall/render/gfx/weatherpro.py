"""Pictures of the professional weather panels (#568, docs/weather-pro.md): meteogram, station plot, observation
table, METAR-style line, wind limit band, wind components. Pillow only, no I/O; runs in the gfx worker thread via
``render_pixels`` of the widgets in ``plugins/_weather_pro.py``, which also prepare the data (plain dicts and
strings, already converted and already blanked to ``---`` when the data is stale).

The look follows docs/design/weather-graphics.md section 10: dark, neutral numbers, colour only for a threshold
state (amber warn, red alarm, grey unknown), fixed scales, every panel labelled with its unit. Every function accepts
any size from 1x1 up and draws what fits. Drawing is done at twice the size and scaled down for smooth lines."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx import scene
from ttywall.render.gfx.clockface import mix

RGB = tuple[int, int, int]
SS = 2
AMBER: RGB = (255, 170, 40)
RED: RGB = (255, 76, 64)
UNKNOWN: RGB = (96, 100, 110)
T_LINE: RGB = (236, 120, 100)     # series identity, not a state colour
TD_LINE: RGB = (110, 200, 150)
P_LINE: RGB = (176, 160, 230)
RAIN_COL: RGB = (90, 160, 235)

# WMO code table 0200 shapes in a unit box, y down
TEND_GLYPH = {0: [(0, 1), (0.5, 0), (1, 0.5)], 1: [(0, 1), (0.5, 0), (1, 0)], 2: [(0, 1), (1, 0)],
              3: [(0, 0.5), (0.4, 1), (1, 0)], 4: [(0, 0.5), (1, 0.5)], 5: [(0, 0), (0.6, 1), (1, 0.5)],
              6: [(0, 0), (0.5, 1), (1, 1)], 7: [(0, 0), (1, 1)], 8: [(0, 0), (0.5, 0), (1, 1)]}


class Pal:
    """Colours of one picture, derived from the display's text colours (``PixelEnv``)."""

    def __init__(self, fg: RGB, bg: RGB, accent: RGB) -> None:
        self.fg, self.bg, self.accent = fg, bg, accent
        self.soft = mix(fg, bg, 0.30)
        self.dim = mix(fg, bg, 0.55)
        self.grid = mix(fg, bg, 0.82)
        self.axis = mix(fg, bg, 0.68)

    def level(self, lvl: int) -> RGB:
        """0 neutral, 1 warn, 2 alarm, -1 unknown."""
        return {0: self.fg, 1: AMBER, 2: RED}.get(lvl, UNKNOWN)


class Surf:
    """A drawing surface at ``SS`` times the size; coordinates are in output pixels."""

    def __init__(self, w: int, h: int, bg: RGB) -> None:
        self.w, self.h = max(1, w), max(1, h)
        self.img = Image.new("RGB", (self.w * SS, self.h * SS), bg)
        self.d = ImageDraw.Draw(self.img)

    def p(self, v: float) -> float:
        return v * SS

    def line(self, pts: Sequence[tuple[float, float]], col: RGB, width: float = 1.0) -> None:
        if len(pts) < 2:
            return
        pp = [(self.p(x), self.p(y)) for x, y in pts]
        self.d.line(pp, fill=col, width=max(1, round(width * SS)), joint="curve")

    def poly(self, pts: Sequence[tuple[float, float]], fill: RGB | None, outline: RGB | None = None, width: float = 1.0) -> None:
        pp = [(self.p(x), self.p(y)) for x, y in pts]
        self.d.polygon(pp, fill=fill, outline=outline, width=max(1, round(width * SS)))

    def circle(self, x: float, y: float, r: float, fill: RGB | None = None, outline: RGB | None = None, width: float = 1.0) -> None:
        self.d.ellipse([self.p(x - r), self.p(y - r), self.p(x + r), self.p(y + r)], fill=fill, outline=outline,
                       width=max(1, round(width * SS)))

    def rect(self, x: float, y: float, w: float, h: float, fill: RGB) -> None:
        if w > 0 and h > 0:
            self.d.rectangle([self.p(x), self.p(y), max(self.p(x), self.p(x + w) - 1), max(self.p(y), self.p(y + h) - 1)], fill=fill)

    def font(self, size: float, bold: bool = False):  # noqa: ANN201
        return scene.font(max(6, round(size * SS)), bold)

    def width(self, s: str, size: float, bold: bool = False) -> float:
        return self.font(size, bold).getlength(s) / SS

    def text(self, x: float, y: float, s: str, size: float, fill: RGB, anchor: str = "ls", bold: bool = False) -> float:
        self.d.text((self.p(x), self.p(y)), s, font=self.font(size, bold), fill=fill, anchor=anchor)
        return self.width(s, size, bold)

    def done(self) -> Image.Image:
        return self.img.resize((self.w, self.h), Image.LANCZOS)


def pol(x: float, y: float, r: float, deg: float) -> tuple[float, float]:
    a = math.radians(deg)
    return x + r * math.sin(a), y - r * math.cos(a)


def nice_top(v: float, steps: Sequence[float] = (1, 2, 5)) -> float:
    """The smallest 1, 2 or 5 times a power of ten that is at least ``v`` (fixed, never stretched to the data)."""
    if v <= 0:
        return 1.0
    k = 10 ** math.floor(math.log10(v))
    for m in steps:
        if m * k >= v - 1e-9:
            return m * k
    return 10 * k


def barb(s: Surf, x: float, y: float, from_deg: float, knots: float, length: float, col: RGB, width: float = 1.6,
         calm_r: float = 5) -> None:
    """Wind barb rooted at (x, y), shaft toward the from-bearing: short barb 5 kt, long 10 kt, pennant 50 kt (rounded
    to 5 kt, northern-hemisphere side); a double circle when calm."""
    k5 = int(round(knots / 5.0)) * 5
    if k5 < 5:
        s.circle(x, y, calm_r, outline=col, width=width)
        s.circle(x, y, calm_r * 0.45, outline=col, width=width)
        return
    ex, ey = pol(x, y, length, from_deg)
    s.line([(x, y), (ex, ey)], col, width)
    ux, uy = (ex - x) / length, (ey - y) / length
    fx, fy = pol(0, 0, 1, from_deg + 90)
    fl, step, lean, pos = length * 0.42, length * 0.13, 0.35, 0.0
    n50, rest = divmod(k5, 50)
    n10, n5 = divmod(rest, 10)
    for _ in range(n50):
        bx, by = ex - ux * pos, ey - uy * pos
        b2x, b2y = ex - ux * (pos + step * 1.3), ey - uy * (pos + step * 1.3)
        s.poly([(bx, by), (b2x, b2y), (bx + fx * fl, by + fy * fl)], col)
        pos += step * 1.6
    for _ in range(n10):
        bx, by = ex - ux * pos, ey - uy * pos
        s.line([(bx, by), (bx + (fx + ux * lean) * fl, by + (fy + uy * lean) * fl)], col, width)
        pos += step
    for _ in range(n5):
        pos = pos or step
        bx, by = ex - ux * pos, ey - uy * pos
        s.line([(bx, by), (bx + (fx + ux * lean) * fl * 0.5, by + (fy + uy * lean) * fl * 0.5)], col, width)
        pos += step


def tendency_glyph(s: Surf, x: float, y: float, code: int, w: float, h: float, col: RGB, width: float = 1.8) -> None:
    pts = TEND_GLYPH.get(code)
    if pts:
        s.line([(x + px * w, y + py * h) for px, py in pts], col, width)


def thunder(s: Surf, x: float, y: float, size: float, col: RGB) -> None:
    """Present weather thunderstorm (WMO ww 95 style): a bracket with a bolt."""
    s.line([(x - size * 0.35, y - size * 0.45), (x - size * 0.35, y + size * 0.5)], col, 2.2)
    s.line([(x - size * 0.35, y - size * 0.45), (x + size * 0.3, y - size * 0.45), (x + size * 0.02, y + size * 0.05),
            (x + size * 0.3, y + size * 0.05), (x + size * 0.08, y + size * 0.42)], col, 2.2)
    s.poly([(x + size * 0.08, y + size * 0.55), (x - size * 0.02, y + size * 0.34), (x + size * 0.2, y + size * 0.36)], col)


def _blank(w: int, h: int, pal: Pal, msg: str) -> Image.Image:
    s = Surf(w, h, pal.bg)
    size = max(8.0, min(h * 0.3, w / max(4, len(msg)) * 1.6, 28.0))
    s.text(w / 2, h / 2, msg, size, UNKNOWN, "mm")
    return s.done()


# ---------------------------------------------------------------- meteogram
def _segments(xs: Sequence[float], vals: Sequence[float | None], fy) -> list[list[tuple[float, float]]]:
    out: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    for x, v in zip(xs, vals):
        if v is None:
            if len(cur) > 1:
                out.append(cur)
            cur = []
        else:
            cur.append((x, fy(v)))
    if len(cur) > 1:
        out.append(cur)
    return out


def _hours(t0: float, t1: float, tz: Any, every: int = 3) -> list[tuple[float, str]]:
    """Local hours divisible by ``every`` inside (t0, t1), with their labels."""
    out = []
    t = (int(t0) // 3600 + 1) * 3600
    while t < t1:
        h = datetime.fromtimestamp(t, tz).hour
        if h % every == 0:
            out.append((t, f"{h:02d}"))
        t += 3600
    return out


def meteogram(w: int, h: int, d: Mapping[str, Any], pal: Pal, tz: Any) -> Image.Image:
    """24 h (``d['hours']``) stacked panels on one time axis, now at the right: temperature and dew point, pressure
    with the tendency, wind barbs and speed with gust bars, rain bars. ``d`` is built by ``_weather_pro.meteo_data``."""
    if not d.get("live"):
        return _blank(w, h, pal, d.get("stale_text") or "---")
    s = Surf(w, h, pal.bg)
    fs = max(8.0, min(14.0, h / 26))
    lm = round(fs * 3.4)
    rm = round(min(w * 0.24, fs * 15)) if w >= 520 else 0
    x0, x1 = lm, w - rm - 6
    tb = fs + 4
    now, span = d["now"], d["hours"] * 3600.0
    t0 = now - span
    big = h >= 190
    weights = [("T", 0.30), ("P", 0.18), ("B", 0.14), ("W", 0.24), ("R", 0.14)] if big else \
              [("T", 0.36), ("P", 0.22), ("W", 0.26), ("R", 0.16)]
    top = 3.0
    avail = h - tb - top
    panels: dict[str, tuple[float, float]] = {}
    y = top
    for k, wt in weights:
        panels[k] = (y + 2, y + avail * wt - 2)
        y += avail * wt

    def tx(t: float) -> float:
        return x0 + (t - t0) / span * (x1 - x0)

    for t, lab in _hours(t0, now, tz):
        X = tx(t)
        s.line([(X, top), (X, h - tb)], pal.grid, 1)
        s.text(X, h - 3, lab, fs - 1, pal.dim, "ms")
    s.line([(x1, top), (x1, h - tb)], pal.soft, 1.4)
    s.text(x1, h - 3, "now", fs - 1, pal.soft, "ms", True)
    for a, b in panels.values():
        s.line([(x0, b), (x1, b)], pal.axis, 1)

    def label(key: str, name: str, unit: str) -> None:
        a, b = panels[key]
        if b - a >= fs * 2.2:
            wd = s.text(x0 + 4, a + fs, name, fs, pal.soft, "ls", True)
            s.text(x0 + 8 + wd, a + fs, unit, fs - 2, pal.dim)

    def summary(key: str, items: Sequence[tuple[str, RGB, float]], sub: Sequence[str]) -> None:
        if not rm:
            return
        a, _ = panels[key]
        sx, sy = x1 + 10, a + fs * 1.6
        for txt, col, size in items:
            sx += s.text(sx, sy, txt, size, col, "ls", True) + 8
        for i, line in enumerate(sub):
            s.text(x1 + 10, sy + (i + 1) * (fs + 2), line, fs - 1, pal.dim)

    temp = d.get("temp") or []
    a, b = panels["T"]
    rows = d.get("rows") or []
    dews = [(r["ts"] + 1800, r["dew"]) for r in rows if r.get("dew") is not None]
    vals = [v for v in temp if v is not None] + [v for _, v in dews]
    if vals:
        lo = 5 * math.floor(min(vals) / 5)
        hi = max(lo + 10, 5 * math.ceil(max(vals) / 5))
        fy = lambda v: b - (v - lo) / (hi - lo) * (b - a)  # noqa: E731
        for v in range(int(lo), int(hi) + 1, 5):
            if lo < v < hi:
                s.line([(x0, fy(v)), (x1, fy(v))], pal.grid, 1)
        s.text(x0 - 5, fy(hi) + fs * 0.4, f"{hi:g}", fs - 1, pal.dim, "rs")
        s.text(x0 - 5, fy(lo), f"{lo:g}", fs - 1, pal.dim, "rs")
        if dews:
            s.line([(tx(t), fy(v)) for t, v in dews if t <= now + 600], TD_LINE, 1.8)
        n = len(temp)
        for seg in _segments([x0 + (x1 - x0) * i / max(1, n - 1) for i in range(n)], temp, fy):
            s.line(seg, T_LINE, 2.4)
    label("T", "T / Td", d.get("tu", ""))
    summary("T", [(d.get("t_now", "---"), T_LINE, fs * 1.6), (d.get("td_now", "---"), TD_LINE, fs * 1.6)],
            [f"max {d.get('hi', '---')} @{d.get('hi_t', '--:--')}", f"min {d.get('lo', '---')} @{d.get('lo_t', '--:--')}"])

    a, b = panels["P"]
    press = d.get("press") or []
    pv = [v for v in press if v is not None]
    if pv:
        step = 5.0 if max(pv) > 100 else 0.2
        lo = step * math.floor(min(pv) / step)
        hi = max(lo + 2 * step, step * math.ceil(max(pv) / step))
        fy = lambda v: b - (v - lo) / (hi - lo) * (b - a)  # noqa: E731
        s.text(x0 - 5, fy(hi) + fs * 0.4, f"{hi:g}", fs - 1, pal.dim, "rs")
        s.text(x0 - 5, fy(lo), f"{lo:g}", fs - 1, pal.dim, "rs")
        n = len(press)
        for seg in _segments([x0 + (x1 - x0) * i / max(1, n - 1) for i in range(n)], press, fy):
            s.line(seg, P_LINE, 2.4)
    label("P", "Pressure", d.get("pu", ""))
    if rm and "p_now" in d:
        a_, _ = panels["P"]
        sx = x1 + 10
        sx += s.text(sx, a_ + fs * 1.6, d["p_now"], fs * 1.6, P_LINE, "ls", True) + 8
        code = d.get("code")
        if code is not None:
            tendency_glyph(s, sx, a_ + fs * 0.7, code, fs * 1.4, fs * 0.9, pal.soft)
        s.text(x1 + 10, a_ + fs * 1.6 + fs + 2, d.get("code_text", ""), fs - 1, pal.soft)
        s.text(x1 + 10, a_ + fs * 1.6 + 2 * (fs + 2), d.get("word", ""), fs - 1, pal.dim)

    kf = d.get("kn_per_unit")
    if "B" in panels and kf:
        a, b = panels["B"]
        for r in rows:
            if r.get("wind") is None or r.get("dir") is None:
                continue
            X = tx(min(r["ts"] + 1800, now))
            if X < x0 or X > x1:
                continue
            barb(s, X, (a + b) / 2, r["dir"], r["wind"] * kf, min(fs * 1.9, (b - a) * 0.45), pal.soft, 1.4, 3)
        label("B", "Barbs", "kt hourly")

    a, b = panels["W"]
    gusts = [r["gust"] for r in rows if r.get("gust") is not None]
    winds = [v for v in (d.get("wind") or []) if v is not None]
    wtop = nice_top(max(gusts + winds + [0.0]) * 1.05 or 1.0)
    fy = lambda v: b - min(v, wtop) / wtop * (b - a)  # noqa: E731
    cw = (x1 - x0) / max(1.0, span / 3600)
    for r in rows:
        if r.get("gust") is None:
            continue
        X = tx(r["ts"])
        if X + cw < x0 or X > x1:
            continue
        lv = 2 if d.get("alarm") and r["gust"] >= d["alarm"] else 1 if d.get("warn") and r["gust"] >= d["warn"] else 0
        col = mix(pal.level(lv), pal.bg, 0.6) if lv else mix(pal.fg, pal.bg, 0.72)
        s.rect(max(x0, X) + 1, fy(r["gust"]), cw - 2, b - fy(r["gust"]), col)
    n = len(d.get("wind") or [])
    if n:
        for seg in _segments([x0 + (x1 - x0) * i / max(1, n - 1) for i in range(n)], d["wind"], fy):
            s.line(seg, pal.fg, 2.0)
    for v, lv in ((d.get("warn"), 1), (d.get("alarm"), 2)):
        if v and v <= wtop:
            X = x0
            while X < x1:
                s.line([(X, fy(v)), (min(X + 6, x1), fy(v))], mix(pal.level(lv), pal.bg, 0.25), 1.2)
                X += 12
    s.text(x0 - 5, fy(wtop) + fs * 0.4, f"{wtop:g}", fs - 1, pal.dim, "rs")
    s.text(x0 - 5, b, "0", fs - 1, pal.dim, "rs")
    label("W", "Wind", d.get("wu", ""))
    summary("W", [(d.get("w_now", "---"), pal.fg, fs * 1.6), (d.get("g_now", ""), pal.level(d.get("g_level", 0)), fs * 1.6)],
            [f"max G {d.get('gmax', '---')} @{d.get('gmax_t', '--:--')}", "bar gust, line mean"])

    a, b = panels["R"]
    rr = [(r["ts"], r["rain"]) for r in rows if r.get("rain") is not None]
    rtop = nice_top(max([v for _, v in rr] + [0.0]) * 1.05 or 1.0)
    for t, v in rr:
        X = tx(t)
        if v <= 0 or X + cw < x0 or X > x1:
            continue
        hh = max(2.0, (b - a) * min(v, rtop) / rtop)
        s.rect(max(x0, X) + 1, b - hh, cw - 2, hh, RAIN_COL)
    s.text(x0 - 5, a + fs * 0.4, f"{rtop:g}", fs - 1, pal.dim, "rs")
    label("R", "Rain", f"{d.get('ru', '')}/h")
    summary("R", [(d.get("rain_total", "---"), RAIN_COL, fs * 1.6)], [f"{d.get('ru', '')} in {d['hours']} h"])
    # observation time and age, one quiet line over the right column
    if rm:
        s.text(w - 4, h - 3, d.get("obs_text", ""), fs - 1, pal.dim, "rs")
    return s.done()


# ---------------------------------------------------------------- station plot
def station_plot(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """The surface station model: T upper left, Td lower left, coded pressure upper right with the 3-h change and the
    tendency glyph under it, present weather left of the centre, a wind barb from the from-direction and the
    automatic-station triangle in place of the cloud circle. ``d`` comes from ``_weather_pro.plot_data``."""
    if not d.get("live"):
        return _blank(w, h, pal, d.get("stale_text") or "---")
    s = Surf(w, h, pal.bg)
    u = min(w / 3.6, h / 3.0)
    cx, cy = w / 2, h * 0.5
    col = pal.fg
    fs = max(9.0, u * 0.42)
    state = d.get("wind_state", "barb" if d.get("wind_kn") is not None and d.get("dir") is not None else "calm")
    if state == "barb":
        barb(s, cx, cy, d["dir"], d["wind_kn"], u * 1.2, col, max(1.5, u * 0.03), u * 0.12)
    elif state == "calm":
        barb(s, cx, cy, 0, 0, u, col, max(1.5, u * 0.03), u * 0.12)
    # missing: no barb and no calm circle (a missing wind is not a calm)
    r = u * 0.14
    s.poly([(cx, cy - r), (cx - r * 0.9, cy + r * 0.6), (cx + r * 0.9, cy + r * 0.6)], pal.bg, col, max(1.5, u * 0.03))
    s.text(cx - u * 0.45, cy - u * 0.38, d.get("t", "---"), fs, col, "rs", True)
    s.text(cx - u * 0.45, cy + u * 0.62, d.get("td", "---"), fs, col, "rs", True)
    s.text(cx + u * 0.35, cy - u * 0.38, d.get("slp", "---"), fs, col, "ls", True)
    tw = s.text(cx + u * 0.35, cy + u * 0.2, d.get("chg", "---"), fs * 0.75, col, "ls")
    if d.get("code") is not None:
        tendency_glyph(s, cx + u * 0.4 + tw, cy + u * 0.02, d["code"], u * 0.3, u * 0.22, col, max(1.5, u * 0.03))
    ww = d.get("ww")
    if ww == "ts":
        thunder(s, cx - u * 1.25, cy + u * 0.12, u * 0.45, col)
    elif ww == "rain":
        s.circle(cx - u * 1.25, cy + u * 0.12, u * 0.09, fill=col)
    elif ww == "hail":
        s.poly([(cx - u * 1.35, cy + u * 0.04), (cx - u * 1.15, cy + u * 0.04), (cx - u * 1.25, cy + u * 0.22)], None, col, 2)
    ky = h - 4
    for i, line in enumerate(reversed(d.get("key") or [])):
        ks = max(7.0, min(11.0, w / max(20, len(line)) * 1.6))
        s.text(4, ky - i * (ks + 3), line, ks, pal.dim)
    return s.done()


# ---------------------------------------------------------------- tables and lines in a mono font
def mono_rows(w: int, h: int, header: Sequence[str] | None, rows: Sequence[Sequence[tuple[str, int]]],
              widths: Sequence[int], aligns: Sequence[str], pal: Pal, title: str = "", sub: str = "") -> Image.Image:
    """A character table in the mono font: ``rows`` are lists of (text, level) per column, ``widths`` in characters,
    ``aligns`` ``l`` or ``r``. The font size is the largest at which the full width fits; rows that do not fit are cut."""
    s = Surf(w, h, pal.bg)
    nch = sum(widths) + len(widths) - 1
    probe = s.font(10, False)
    cw10 = probe.getlength("0") / SS
    size = max(7.0, min(40.0, 10 * (w - 8) / (cw10 * max(1, nch))))
    cw = s.width("0", size)
    lh = size * 1.35
    y = size + 2
    xs = []
    x = 4.0
    for wd in widths:
        xs.append(x)
        x += (wd + 1) * cw
    if title:
        s.text(4, y, title, size, pal.soft, "ls", True)
        y += lh
    if sub:
        s.text(4, y, sub, size * 0.85, pal.dim, "ls")
        y += lh
    if header:
        for i, t in enumerate(header):
            _cell(s, xs[i], widths[i], cw, aligns[i], y, t, size, pal.dim)
        y += lh * 0.5
        s.line([(4, y), (w - 4, y)], pal.grid, 1)
        y += lh * 0.8
    for ri, row in enumerate(rows):
        if y > h:
            break
        for i, (t, lv) in enumerate(row):
            col = pal.level(lv) if lv else (pal.fg if ri == 0 else pal.soft)
            _cell(s, xs[i], widths[i], cw, aligns[i], y, t, size, col, ri == 0)
        y += lh
    return s.done()


def _cell(s: Surf, x: float, wd: int, cw: float, al: str, y: float, t: str, size: float, col: RGB, bold: bool = False) -> None:
    if al == "r":
        s.text(x + wd * cw, y, t, size, col, "rs", bold)
    else:
        s.text(x, y, t, size, col, "ls", bold)


def text_line(w: int, h: int, text: str, pal: Pal, lvl: int = 0) -> Image.Image:
    """One line of text, as large as the box allows, wrapped on spaces into as many lines as fit."""
    s = Surf(w, h, pal.bg)
    words = text.split(" ")
    best = None
    for nlines in range(1, 5):
        per = -(-len(words) // nlines)
        lines = [" ".join(words[i:i + per]) for i in range(0, len(words), per)]
        longest = max(len(x) for x in lines)
        cw10 = s.font(10).getlength("0") / SS
        size = min(10 * (w - 8) / (cw10 * max(1, longest)), (h - 4) / (nlines * 1.3), 48.0)
        if best is None or size > best[0]:
            best = (size, lines)
    size, lines = best
    size = max(7.0, size)
    y = (h - len(lines) * size * 1.3) / 2 + size * 1.05
    for ln in lines:
        s.text(4, y, ln, size, pal.level(lvl), "ls", True)
        y += size * 1.3
    return s.done()


# ---------------------------------------------------------------- wind limits
def wind_limits(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """The limit band on a fixed scale 0..``scale``: neutral up to warn, amber to alarm, red above, a marker for the
    value, the statistic named in the title and the state with its start time under it."""
    if not d.get("configured", True):
        return _blank(w, h, pal, d.get("state", "---"))
    s = Surf(w, h, pal.bg)
    fs = max(8.0, min(h * 0.16, 22.0))
    title, limits = d.get("title", "WIND LIMITS"), d.get("limits", "")
    need = s.width(title, fs, True) + s.width(limits, fs) + 8 + fs
    hs = max(7.0, fs * min(1.0, w / need))                       # title and limits share one line without touching
    s.text(4, fs + 2, title, hs, pal.soft, "ls", True)
    s.text(w - 4, fs + 2, limits, hs, pal.dim, "rs")
    x0, x1 = 6, w - 6
    by0, by1 = fs * 2.2, fs * 2.2 + max(8.0, h * 0.2)
    scale = d.get("scale") or 1.0
    warn, alarm = d.get("warn"), d.get("alarm")

    def X(v: float) -> float:
        return x0 + min(max(v, 0), scale) / scale * (x1 - x0)

    s.rect(x0, by0, x1 - x0, by1 - by0, mix(pal.fg, pal.bg, 0.85))
    if warn is not None:
        s.rect(X(warn), by0, X(alarm if alarm is not None else scale) - X(warn), by1 - by0, mix(AMBER, pal.bg, 0.45))
    if alarm is not None:
        s.rect(X(alarm), by0, X(scale) - X(alarm), by1 - by0, mix(RED, pal.bg, 0.45))
    for v, lv in ((warn, 1), (alarm, 2)):
        if v is not None:
            s.line([(X(v), by0 - 3), (X(v), by1 + 3)], pal.level(lv), 2)
    s.text(x0, by1 + fs + 2, "0", fs - 2, pal.dim, "ls")
    s.text(x1, by1 + fs + 2, f"{scale:g}", fs - 2, pal.dim, "rs")
    val = d.get("value")
    if val is not None and d.get("live", True):
        mx = X(val)
        s.poly([(mx, by0 - 1), (mx - 6, by0 - 9), (mx + 6, by0 - 9)], pal.level(d.get("level", 0)))
        s.line([(mx, by0), (mx, by1)], pal.fg, 2.5)
    s.text(4, h - 4, d.get("state", "---"), fs * 1.3, pal.level(d.get("level", 0) if d.get("live", True) else -1), "ls", True)
    return s.done()


# ---------------------------------------------------------------- wind components
def wind_components(w: int, h: int, d: Mapping[str, Any], pal: Pal) -> Image.Image:
    """Runway-relative wind: the axis drawn upright, an arrow for the wind (2-min mean) coming from its side, head or
    tail and crosswind as numbers for the mean and the 10-min gust; a component past its limit is amber."""
    s = Surf(w, h, pal.bg)
    fs = max(8.0, min(h * 0.09, 18.0))
    s.text(4, fs + 2, d.get("title", ""), fs, pal.soft, "ls", True)
    if not d.get("live"):
        s.text(w / 2, h / 2, "---", fs * 2, UNKNOWN, "mm")
        return s.done()
    cx, cy = w * 0.27, h * 0.55
    r = min(w * 0.24, h * 0.38)
    s.rect(cx - r * 0.08, cy - r, r * 0.16, 2 * r, pal.axis)
    s.line([(cx, cy - r * 0.9), (cx, cy + r * 0.9)], pal.bg, 1)
    rel = d.get("rel")
    if rel is not None:
        ex, ey = pol(cx, cy, r * 0.95, rel)                          # the wind comes from here
        s.line([(ex, ey), (cx, cy)], pal.fg, 3)
        hx, hy = pol(0, 0, 1, rel + 180)
        s.poly([(cx, cy), (cx - hx * r * 0.2 + hy * r * 0.1, cy - hy * r * 0.2 - hx * r * 0.1),
                (cx - hx * r * 0.2 - hy * r * 0.1, cy - hy * r * 0.2 + hx * r * 0.1)], pal.fg)
    x = w * 0.5
    c1, c2 = d.get("cols") or ("2m mean", "G10m")
    s.text(x + (w - x) * 0.5, fs * 2.6, c1, fs, pal.dim, "rs")
    s.text(w - 6, fs * 2.6, c2, fs, pal.dim, "rs")
    for i, row in enumerate(d.get("rows") or []):
        y = fs * 4.4 + i * fs * 2.2
        s.text(x + (w - x) * 0.5, y, row["mean"][0], fs * 1.2, pal.level(row["mean"][1]), "rs", True)
        s.text(w - 6, y, row["gust"][0], fs * 1.2, pal.level(row["gust"][1]), "rs", True)
    s.text(w - 6, h - 4, d.get("note", ""), fs * 0.9, pal.dim, "rs")
    return s.done()
