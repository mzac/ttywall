"""The picture of the core ``history`` graph (#162): up to six rows on one shared time axis. Each row: a header line
(label, max and min with their times, the current value with its unit, amber/red past a configured limit, ``---`` when
stale) and a panel with the graph (area or line, the row's fixed or rounded scale with its end values, the limits as
dashed lines, a gap in the data stays empty); under the rows the hour labels with ``now`` at the right and the data age.

Pillow only, no I/O: it runs in the gfx worker thread (``HistoryPixels.render_pixels``). Colours follow the display's
text colours (``PixelEnv``); the graph uses the theme role ``spark`` when the theme sets one, else the accent.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from PIL import Image, ImageDraw

from ttywall.render.gfx import scene
from ttywall.render.gfx.wx import CRIT, WARN, mix
from ttywall.render import weatherwidgets as WW

RGB = tuple[int, int, int]
MIN_TEXT = 9          # px: smaller text is left out


def _font(px: float, bold: bool = False):  # noqa: ANN202
    return scene.font(max(MIN_TEXT, round(px)), bold)


def _fit(dr: ImageDraw.ImageDraw, text: str, f: Any, room: float) -> str:
    """``text`` shortened with ``…`` to ``room`` pixels ("" when not even one letter fits)."""
    if room <= 0:
        return ""
    if dr.textlength(text, font=f) <= room:
        return text
    while text and dr.textlength(text + "…", font=f) > room:
        text = text[:-1]
    return text + "…" if text else ""


def _dashed(dr: ImageDraw.ImageDraw, x0: int, x1: int, y: int, col: RGB, dash: int) -> None:
    x = x0
    while x < x1:
        dr.line((x, y, min(x1, x + dash), y), fill=col, width=1)
        x += 2 * dash


def draw(w: int, h: int, m: Any, env: Any) -> Image.Image:
    """The picture of ``m`` (``historypixels.HistoryModel``), exactly ``w`` x ``h`` RGB."""
    w, h = max(8, w), max(8, h)
    fg, bg = tuple(env.fg), tuple(env.bg)
    graph = env.role("spark", tuple(env.accent)) if hasattr(env, "role") else tuple(env.accent)
    label, dim, track, panel = mix(fg, bg, 0.35), mix(fg, bg, 0.55), mix(fg, bg, 0.82), mix(fg, bg, 0.94)
    img = Image.new("RGB", (w, h), bg)
    dr = ImageDraw.Draw(img)
    n = max(1, len(m.rows))
    fs = max(MIN_TEXT, min(28, h / (n * 4.2 + 1.5), w / 34))   # text size: about a quarter of a row block
    f, fb, fsm = _font(fs), _font(fs, True), _font(fs * 0.8)
    pad = max(2, round(fs * 0.4))
    axis_h = round(fs * 1.5) if h >= n * fs * 3 + fs * 1.5 else 0
    block = (h - axis_h) / n
    sc_w = round(dr.textlength("-8888.8", font=fsm)) + pad if w >= 200 else 0   # room for the scale labels
    gx0, gx1 = pad + sc_w, w - pad - 1
    t0, span = m.now_t - m.hours * 3600, m.hours * 3600

    def xof(t: float) -> float:
        return gx0 + (t - t0) / span * (gx1 - gx0)

    for i, r in enumerate(m.rows):
        y = round(i * block)
        head = round(fs * 1.35) if block >= fs * 3 else 0
        # header: label left, value right (bold, coloured by its limit), max/min between them when there is room
        if head:
            val_col = dim if r.level < 0 else (CRIT if r.level == 2 else WARN if r.level == 1 else fg)
            vw = dr.textlength(r.now_txt, font=fb)
            dr.text((w - pad - vw, y), r.now_txt, font=fb, fill=val_col)
            lab = _fit(dr, r.label, f, w - 3 * pad - vw)
            dr.text((pad, y), lab, font=f, fill=label)
            if r.mm:
                x = pad + dr.textlength(lab, font=f) + 2 * fs
                if x + dr.textlength(r.mm, font=fsm) <= w - pad - vw - 2 * fs:
                    dr.text((x, y + fs * 0.15), r.mm, font=fsm, fill=dim)
        py0, py1 = y + head, round((i + 1) * block) - max(1, pad // 2)
        if py1 - py0 < 4:
            continue
        dr.rectangle((gx0, py0, gx1, py1), fill=panel)
        # hour gridlines (every 3 h up to a day, 6 h or 12 h beyond), the same as the axis labels
        every = 3 if m.hours <= 24 else 6 if m.hours <= 72 else 12
        for t in range(int((math.floor(t0 / 3600) + 1) * 3600), int(m.now_t) + 1, 3600):
            if WW.local_dt(t, m.tz).hour % every == 0:
                x = round(xof(t))
                dr.line((x, py0, x, py1), fill=track)
        if r.empty:
            dr.text((gx0 + pad, py0 + pad), r.empty, font=fsm, fill=dim)
            continue
        lo, hi = r.lo, r.hi if r.hi > r.lo else r.lo + 1.0

        def yof(v: float, _lo: float = lo, _hi: float = hi, _a: int = py0, _b: int = py1) -> float:
            return _b - (min(_hi, max(_lo, v)) - _lo) / (_hi - _lo) * (_b - _a)

        if sc_w and py1 - py0 >= fs * 1.6:
            for v, yy in ((hi, py0), (lo, py1 - fs * 0.8)):
                txt = WW.fmt_num(v)
                dr.text((gx0 - pad // 2 - dr.textlength(txt, font=fsm), yy), txt, font=fsm, fill=dim)
        for lim, col in ((r.warn, WARN), (r.crit, CRIT)):
            if lim is not None and lo < lim < hi:
                _dashed(dr, gx0, gx1, round(yof(lim)), mix(col, panel, 0.35), max(3, round(fs * 0.4)))
        line = graph if r.live else dim
        fill = mix(line, panel, 0.6)
        for seg in _segments(r.pts, r.gap):
            xy = [(xof(t), yof(v)) for t, v in seg]
            if len(xy) == 1:
                xy = [(xy[0][0] - 1, xy[0][1]), (xy[0][0] + 1, xy[0][1])]
            if r.style == "area":
                dr.polygon([(xy[0][0], py1), *xy, (xy[-1][0], py1)], fill=fill)
            dr.line(xy, fill=line, width=max(1, round(fs / 9)), joint="curve")
            if r.live and (r.warn is not None or r.crit is not None):
                for (t, v), (x, yy) in zip(seg, xy):            # the points past a limit in its colour
                    over = _over(v, r)
                    if over:
                        dr.rectangle((x - 1, yy - 1, x + 1, yy + 1), fill=CRIT if over == 2 else WARN)
    if axis_h:
        ya = h - axis_h + round(fs * 0.2)
        aw = dr.textlength(m.age, font=fsm) if w >= 480 else 0
        if aw:
            dr.text((w - pad - aw, ya), m.age, font=fsm, fill=dim)
        right = w - pad - aw - (2 * fs if aw else 0)
        nw = dr.textlength("now", font=fsm)
        if xof(m.now_t) - nw <= right:
            dr.text((xof(m.now_t) - nw, ya), "now", font=fsm, fill=dim)
            right = xof(m.now_t) - nw - fs
        end = -1e9
        every = 3 if m.hours <= 24 else 6 if m.hours <= 72 else 12
        for t in range(int((math.floor(t0 / 3600) + 1) * 3600), int(m.now_t) + 1, 3600):
            d = WW.local_dt(t, m.tz)
            if d.hour % every:
                continue
            txt = d.strftime("%H:%M")
            tw = dr.textlength(txt, font=fsm)
            x = max(gx0, xof(t) - tw / 2)
            if x <= end + fs or x + tw > right:
                continue
            dr.text((x, ya), txt, font=fsm, fill=dim)
            end = x + tw
    return img


def _over(v: float, r: Any) -> int:
    if r.crit is not None and (v <= r.crit if r.below else v >= r.crit):
        return 2
    if r.warn is not None and (v <= r.warn if r.below else v >= r.warn):
        return 1
    return 0


def _segments(pts: Sequence[tuple[float, float]], gap: float) -> list[list[tuple[float, float]]]:
    """The points split where two neighbours are more than ``gap`` seconds apart (no line across missing data)."""
    out: list[list[tuple[float, float]]] = []
    for p in pts:
        if out and p[0] - out[-1][-1][0] <= gap:
            out[-1].append(p)
        else:
            out.append([p])
    return out
