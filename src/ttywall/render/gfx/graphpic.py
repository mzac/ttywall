"""The picture of the ``graph`` widget (#319): an "Internet" panel in the wall's dark style. Header (title, subtitle,
``updated HH:MM``), a row of four big numbers, a mirrored area graph (the first series above a centre axis, the second
below it with its own scale; the 5-minute average bright, the peak faint, a soft glow under the lines, hourly
gridlines, time labels every 3 hours) and a latency strip with packet-loss ticks.

The look is the owner-approved prototype at 1920x1080; every size is that design scaled by ``k = min(w / 1920,
h / 1080)`` so any box shows the same picture (a box that is not 16:9 gives the extra width or height to the graph).
Pillow only, no I/O: it runs in the gfx worker thread (``GraphWidget.render_pixels``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter

from ttywall.render.gfx import scene

RGB = tuple[int, int, int]
Pts = Sequence[tuple[float, float]]

BG: RGB = (8, 10, 14)
PANEL: RGB = (16, 20, 28)
GRID: RGB = (40, 48, 62)
GRID_HOUR: RGB = (26, 31, 41)
AXIS: RGB = (90, 100, 120)
DIM: RGB = (120, 130, 150)
TXT: RGB = (220, 226, 235)
DOWN: RGB = (64, 200, 255)        # theme role graph_down
UP: RGB = (255, 176, 64)          # graph_up
GREEN: RGB = (140, 220, 140)        # graph_latency
LOSS: RGB = (220, 60, 60)         # graph_loss
LOSS_MIN = 0.5                    # percent loss that gets a tick
NICE = (1, 2, 2.5, 5)


def nice_max(v: float) -> float:
    """The next round maximum for an axis: 1, 2, 2.5, 5 times a power of ten (1, 2, 5, 10, 20, 25, 50, 100, ...)."""
    if not v > 0:
        return 1.0
    e = math.floor(math.log10(v))
    for m in NICE + (10,):
        c = m * 10.0 ** e
        if v <= c * (1 + 1e-9):
            return c
    return 10.0 ** (e + 1)


def rate_unit(peak_bps: float) -> tuple[float, str]:
    """(divisor, unit name) to show a rate: kbit/s below 1 Mbit/s of peak, Mbit/s up to 1 Gbit/s, else Gbit/s."""
    if peak_bps >= 1e9:
        return 1e9, "Gbit/s"
    if peak_bps >= 1e6:
        return 1e6, "Mbit/s"
    return 1e3, "kbit/s"


def fmt_num(v: float) -> str:
    return f"{v:.1f}" if v < 10 else f"{v:.0f}"


@dataclass
class GraphData:
    """What the picture draws (all lists may be empty; ``down``/``up`` are ``(epoch, bit/s)`` points)."""

    title: str = "INTERNET"
    subtitle: str = ""
    span: str = "24 h"              # the range shown, for the labels ("peak 24 h")
    updated: str = ""
    down: Pts = ()
    down_peak: Pts = ()
    up: Pts = ()
    up_peak: Pts = ()
    latency: Pts = ()
    latency_max: Pts = ()
    loss: Pts = ()
    step: float = 300.0             # seconds one point stands for (transferred volume)
    tz: str = "UTC"
    stats: bool = True
    strip: bool = True
    colours: dict[str, RGB] = field(default_factory=dict)


def typical_step(pts: Pts) -> float:
    """The usual time between two points of a series (the lower median)."""
    gaps = sorted(b[0] - a[0] for a, b in zip(pts, pts[1:]))
    return gaps[(len(gaps) - 1) // 2] if gaps else 0.0


def segments(pts: Pts) -> list[list[tuple[float, float]]]:
    """A series cut where points are missing (more than 1.5 usual steps apart): nothing is drawn across a gap."""
    step = typical_step(pts)
    out: list[list[tuple[float, float]]] = []
    for p in pts:
        if out and (step <= 0 or p[0] - out[-1][-1][0] <= 1.5 * step):
            out[-1].append(p)
        else:
            out.append([p])
    return out


def _font(size: float, bold: bool = False):  # noqa: ANN202
    return scene.font(max(7, round(size)), bold)


def _peak(*series: Pts) -> float:
    return max((v for s in series for _t, v in s), default=0.0)


def draw(w: int, h: int, d: GraphData) -> Image.Image:
    """The picture, exactly ``w`` x ``h`` RGB."""
    w, h = max(8, w), max(8, h)
    k = max(0.05, min(w / 1920.0, h / 1080.0))
    c_down = d.colours.get("graph_down", DOWN)
    c_up = d.colours.get("graph_up", UP)
    c_lat = d.colours.get("graph_latency", GREEN)
    c_loss = d.colours.get("graph_loss", LOSS)
    img = Image.new("RGB", (w, h), BG)
    dr = ImageDraw.Draw(img)
    full = h >= 330 and w >= 560          # header, numbers and strip fit; smaller boxes are the graph alone
    m = round(48 * k) if full else max(2, round(6 * k))
    r = max(2, round(14 * k))

    if full:
        _header(dr, w, k, m, d)
        if d.stats:
            _stats(dr, w, k, m, d, c_down, c_up, c_lat)
        gy0 = round(300 * k) if d.stats else round(100 * k)
    else:
        gy0 = m
    strip_h = round(110 * k) if full and d.strip else 0
    ly1 = h - (round(40 * k) if full else m)
    ly0 = ly1 - strip_h
    gy1 = ly0 - round(30 * k) if strip_h else ly1
    gx0, gx1 = m, w - m
    if gy1 - gy0 < 20:
        return img
    dr.rounded_rectangle((gx0, gy0, gx1, gy1), r, fill=PANEL)
    _main(img, dr, k, (gx0, gy0, gx1, gy1), d, c_down, c_up)
    if strip_h:
        dr = ImageDraw.Draw(img)
        _strip(dr, k, (gx0, ly0, gx1, ly1), (gx0 + round(110 * k), gx1 - round(30 * k)), d, c_lat, c_loss)
    return img


def _header(dr: ImageDraw.ImageDraw, w: int, k: float, m: int, d: GraphData) -> None:
    ft = _font(44 * k, True)
    dr.text((m, round(30 * k)), d.title, font=ft, fill=TXT)
    tw = dr.textlength(d.title, font=ft)
    fs = _font(26 * k)
    x = m + tw + 40 * k
    room = w - m - x - ((dr.textlength(d.updated, font=fs) + 30 * k) if d.updated else 0)
    sub = d.subtitle
    while sub and dr.textlength(sub, font=fs) > room:  # a long title + free-text subtitle must not run into "updated"
        sub = sub[:-1]
    dr.text((x, round(44 * k)), sub, font=fs, fill=DIM)
    if d.updated:
        dr.text((w - m, round(44 * k)), d.updated, font=fs, fill=DIM, anchor="ra")


def _stat(dr: ImageDraw.ImageDraw, k: float, x: float, label: str, value: str, unit: str, colour: RGB, sub: str) -> None:
    dr.text((x, 110 * k), label, font=_font(24 * k), fill=DIM)
    fv = _font(84 * k, True)
    dr.text((x, 140 * k), value, font=fv, fill=colour)
    wd = dr.textlength(value, font=fv)
    dr.text((x + wd + 12 * k, 186 * k), unit, font=_font(30 * k), fill=colour)
    dr.text((x, 240 * k), sub, font=_font(22 * k), fill=DIM)


def stats_of(d: GraphData) -> dict[str, object]:
    """The numbers of the stat row and of the text version: now / peak / average per direction, latency, volume."""
    peak_rx = _peak(d.down_peak or d.down)
    peak_tx = _peak(d.up_peak or d.up)
    div, unit = rate_unit(max(peak_rx, peak_tx, _peak(d.down), _peak(d.up)))
    dv = [v for _t, v in d.down]
    uv = [v for _t, v in d.up]
    ping = [v for _t, v in d.latency]
    lmax = _peak(d.latency_max or d.latency)
    return {
        "div": div, "unit": unit,
        "down_now": dv[-1] / div if dv else None, "down_peak": peak_rx / div, "down_avg": (sum(dv) / len(dv) / div) if dv else 0.0,
        "up_now": uv[-1] / div if uv else None, "up_peak": peak_tx / div, "up_avg": (sum(uv) / len(uv) / div) if uv else 0.0,
        "lat_now": ping[-1] if ping else None, "lat_max": lmax, "loss_max": _peak(d.loss),
        "lat_min": min(ping) if ping else 0.0, "lat_hi": max(ping) if ping else 0.0,
        "gb_down": sum(dv) * d.step / 8 / 1e9, "gb_up": sum(uv) * d.step / 8 / 1e9,
    }


def _stats(dr: ImageDraw.ImageDraw, w: int, k: float, m: int, d: GraphData, c_down: RGB, c_up: RGB, c_lat: RGB) -> None:
    s = stats_of(d)
    dash = "--"
    xs = [w * f for f in (0.025, 0.2917, 0.558, 0.7917)]
    unit = str(s["unit"])
    _stat(dr, k, xs[0], "DOWNLOAD now", dash if s["down_now"] is None else fmt_num(float(s["down_now"])), unit, c_down,
          f"peak {d.span} {fmt_num(float(s['down_peak']))}  ·  avg {fmt_num(float(s['down_avg']))}")
    _stat(dr, k, xs[1], "UPLOAD now", dash if s["up_now"] is None else fmt_num(float(s["up_now"])), unit, c_up,
          f"peak {d.span} {fmt_num(float(s['up_peak']))}  ·  avg {fmt_num(float(s['up_avg']))}")
    _stat(dr, k, xs[2], "LATENCY", dash if s["lat_now"] is None else f"{float(s['lat_now']):.0f}", "ms", c_lat,
          f"max {d.span} {float(s['lat_max']):.0f} ms  ·  loss {float(s['loss_max']):.1f} %" if d.latency or d.loss else "not measured")
    _stat(dr, k, xs[3], f"TRANSFERRED {d.span}", f"{float(s['gb_down']):.0f}", "GB", TXT, f"down  ·  {float(s['gb_up']):.1f} GB up")


def _main(img: Image.Image, dr: ImageDraw.ImageDraw, k: float, box: tuple[int, int, int, int], d: GraphData,
          c_down: RGB, c_up: RGB) -> None:
    gx0, gy0, gx1, gy1 = box
    px0, px1 = gx0 + round(110 * k), gx1 - round(30 * k)
    axis = gy0 + int((gy1 - gy0) * 0.72)
    top, bot = gy0 + round(46 * k), gy1 - round(50 * k)   # the unit sits above the top label, clear of it
    if px1 - px0 < 10 or bot - top < 10:
        return
    allpts = [p for s in (d.down, d.down_peak, d.up, d.up_peak) for p in s]
    ts = [t for t, _v in allpts] or [0.0, 1.0]
    t0, t1 = min(ts), max(ts)
    if t1 <= t0:
        t1 = t0 + 1
    div, unit = rate_unit(_peak(d.down, d.down_peak, d.up, d.up_peak))
    dmax = nice_max(_peak(d.down, d.down_peak) / div)
    umax = nice_max(_peak(d.up, d.up_peak) / div)
    tz = ZoneInfo(d.tz)
    fl = _font(20 * k)

    def X(t: float) -> float:
        return px0 + (t - t0) / (t1 - t0) * (px1 - px0)

    def Yd(v: float) -> float:
        return axis - (v / div) / dmax * (axis - top)

    def Yu(v: float) -> float:
        return axis + (v / div) / umax * (bot - axis)

    for frac in (0.25, 0.5, 0.75, 1.0):
        y = axis - frac * (axis - top)
        dr.line((px0, y, px1, y), fill=GRID, width=1)
        dr.text((px0 - 14 * k, y), f"{dmax * frac:g}", font=fl, fill=DIM, anchor="rm")
    for frac in (0.5, 1.0):
        y = axis + frac * (bot - axis)
        dr.line((px0, y, px1, y), fill=GRID, width=1)
        dr.text((px0 - 14 * k, y), f"{umax * frac:g}", font=fl, fill=DIM, anchor="rm")
    dr.text((gx0 + 18 * k, gy0 + 6 * k), unit, font=_font(18 * k), fill=DIM)
    first_hour = (int(t0 // 3600) + 1) * 3600
    for t in range(first_hour, int(t1) + 1, 3600):
        x = X(t)
        hr = datetime.fromtimestamp(t, tz)
        three = hr.hour % 3 == 0
        dr.line((x, top, x, bot), fill=GRID if three else GRID_HOUR, width=1)
        if three:
            dr.text((x, bot + 12 * k), hr.strftime("%H:%M"), font=fl, fill=DIM, anchor="ma")

    # the areas, drawn at 2x on a layer the size of the plot (plus room for the glow) and scaled down: anti-aliased
    S = 2
    pad = round(16 * k) + 2
    lx0, ly0 = max(gx0, px0 - pad), max(gy0, top - pad)
    lx1, ly1 = min(gx1, px1 + pad), min(gy1, bot + pad)
    lw, lh = lx1 - lx0, ly1 - ly0
    layer = Image.new("RGBA", (lw * S, lh * S), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)

    def poly(pts: Pts, Y, colour: RGB, alpha: int) -> None:  # noqa: ANN001
        if len(pts) < 2:
            return
        for part in segments(pts):
            if len(part) == 1:          # a point between two gaps: a short stub
                (t, v), q = part[0], typical_step(pts) / 4
                part = [(max(t0, t - q), v), (min(t1, t + q), v)]
            xy = [((X(t) - lx0) * S, (Y(v) - ly0) * S) for t, v in part]
            ld.polygon([(xy[0][0], (axis - ly0) * S)] + xy + [(xy[-1][0], (axis - ly0) * S)], fill=colour + (alpha,))
            ld.line(xy, fill=colour + (255,), width=max(2, round(3 * k * S)), joint="curve")

    poly(d.down_peak, Yd, c_down, 40)
    poly(d.down, Yd, c_down, 120)
    poly(d.up_peak, Yu, c_up, 40)
    poly(d.up, Yu, c_up, 120)
    layer = layer.resize((lw, lh), Image.Resampling.LANCZOS)
    glow = layer.filter(ImageFilter.GaussianBlur(max(1.0, 6 * k)))
    img.paste(glow, (lx0, ly0), glow)
    img.paste(layer, (lx0, ly0), layer)
    dr = ImageDraw.Draw(img)
    dr.line((px0, axis, px1, axis), fill=AXIS, width=max(1, round(2 * k)))
    dr.text((px1 - 10 * k, top + 6 * k), f"▲ download  (bright = avg, faint = {max(1, round(d.step / 60))}-min peak)", font=fl, fill=c_down, anchor="ra")
    dr.text((px1 - 10 * k, bot - 30 * k), "▼ upload", font=fl, fill=c_up, anchor="ra")


def _strip(dr: ImageDraw.ImageDraw, k: float, box: tuple[int, int, int, int], plot: tuple[int, int], d: GraphData,
           c_lat: RGB, c_loss: RGB) -> None:
    lx0, ly0, lx1, ly1 = box
    dr.rounded_rectangle(box, max(2, round(14 * k)), fill=PANEL)
    fs = _font(18 * k)
    dr.text((lx0 + 18 * k, ly0 + 12 * k), "LATENCY ms", font=fs, fill=DIM)
    ping = list(d.latency)
    if len(ping) < 2:
        return
    ts = [t for t, _v in (d.down or d.up or ping)]
    t0, t1 = min(ts), max(ts)
    if t1 <= t0:
        t1 = t0 + 1
    px0, px1 = plot
    lmax = max(max(v for _t, v in ping) * 1.3, 20)

    def X(t: float) -> float:
        return px0 + (t - t0) / (t1 - t0) * (px1 - px0)

    for part in segments(ping):
        pts = [(X(t), ly1 - 14 * k - (v / lmax) * (ly1 - ly0 - 40 * k)) for t, v in part]
        if len(pts) > 1:
            dr.line(pts, fill=c_lat, width=max(1, round(3 * k)), joint="curve")
    for t, lo in d.loss:
        if lo >= LOSS_MIN:
            dr.line((X(t), ly1 - 30 * k, X(t), ly1 - 8 * k), fill=c_loss, width=max(1, round(3 * k)))
    vals = [v for _t, v in ping]
    dr.text((lx1 - 18 * k, ly0 + 12 * k), f"{min(vals):.0f}–{max(vals):.0f} ms  ·  red = packet loss", font=fs, fill=DIM, anchor="ra")
