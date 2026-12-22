"""The Starlink dish (#746, docs/design/new-graphics.md): the graphics page ``graphics: {scene: starlink}``
(``StarlinkScene``) and the picture of a ``starlink.status`` pixel box (``box_picture``). Link state, a dome with the
blocked share of the sky, throughput, latency, loss, the last hour and the outages of 24 hours. There is no directional
obstruction map: the plugin reads only the share. Pillow only, no I/O; all values come from
``render/starlinkmodel.py``."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Callable, Sequence

from PIL import Image

from ttywall.render import starlinkmodel as SM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import clock_text, zone

DOWN_C = P.CYAN                 # series identity: download
UP_C: P.RGB = (72, 206, 190)    # upload
LAT_C: P.RGB = (236, 200, 110)  # latency
AXIS: P.RGB = (78, 88, 108)
RING: P.RGB = (66, 75, 94)


def _state_colour(level: str) -> P.RGB:
    return P.level_colour(level)


def _value_colour(d: SM.Dish, level: str, value: float | None) -> P.RGB:
    if value is None:
        return wx.UNKNOWN
    return P.level_colour(level) if level in ("warn", "crit") else wx.TXT


def _nice(peak: float, floor: float, step: float) -> float:
    """The scale's maximum: ``floor``, or the next multiple of ``step`` above a larger value."""
    return floor if peak <= floor else math.ceil(min(peak, 1e7) / step) * step


# ---------------------------------------------------------------- parts
def flow_arrow(c: wx.C, cx: float, cy: float, s: float, down: bool, col: P.RGB) -> None:
    """Arrow with a stem; the direction (not the colour) says download or upload."""
    k = 1 if down else -1
    c.line([(cx, cy - k * s * 0.5), (cx, cy + k * s * 0.1)], col, width=s * 0.2, round_cap=False)
    c.poly([(cx, cy + k * s * 0.55), (cx - s * 0.42, cy + k * s * 0.02), (cx + s * 0.42, cy + k * s * 0.02)], col)


def dish_icon(c: wx.C, cx: float, cy: float, s: float, col: P.RGB) -> None:
    """A generic flat-panel antenna on a mast, seen from the side (no vendor shape)."""
    c.line([(cx, cy + s * 0.5), (cx, cy + s * 0.02)], col, width=s * 0.09)
    c.line([(cx - s * 0.24, cy + s * 0.5), (cx + s * 0.24, cy + s * 0.5)], col, width=s * 0.09)
    c.poly([(cx - s * 0.52, cy - s * 0.02), (cx + s * 0.42, cy - s * 0.42), (cx + s * 0.5, cy - s * 0.28),
            (cx - s * 0.44, cy + s * 0.12)], col)


def dome(c: wx.C, cx: float, cy: float, R: float, d: SM.Dish) -> None:
    """The sky as a disc with the dish in the middle, and around it the blocked share of the sky on a gauge arc with
    a fixed 0..20 % scale (more when the value is higher) and the limit marked."""
    face = wx.mix(wx.CARD, wx.BG, 0.5)
    c.circle(cx, cy, R, fill=face)
    c.circle(cx, cy, R * 7 / 9, fill=wx.mix(face, wx.TRACK, 0.35), outline=(88, 98, 116), width=1.5)
    for el in (30, 60):
        c.circle(cx, cy, R * (90 - el) / 90, outline=RING, width=1.2)
    c.circle(cx, cy, R, outline=RING, width=1.5)
    for b in range(0, 360, 30):
        c.line([wx.pol(cx, cy, R, b), wx.pol(cx, cy, R - (9 if b % 90 == 0 else 5), b)],
               wx.SOFT if b % 90 == 0 else wx.DIM, width=1.5, round_cap=False)
    fs = max(13, R * 0.105)
    for i, lab in enumerate("NESW"):
        px, py = wx.pol(cx, cy, R - R * 0.115, i * 90)
        c.circle(px, py, fs * 0.72, fill=face)
        c.text(px, py, lab, fs, wx.TXT if lab == "N" else wx.SOFT, anchor="mm", bold=True)
    dish_icon(c, cx, cy - R * 0.02, R * 0.46, (120, 132, 152))
    v, lim = d.obstruction, d.obstruction_warn
    top = _nice(max(v or 0.0, lim), 20.0, 20.0)
    gr, gw = R + max(14, R * 0.12), max(8, R * 0.055)

    def gb(x: float) -> float:
        return 210.0 + min(max(x, 0.0), top) / top * 300.0

    if 0 < lim < top:
        c.arc(cx, cy, gr, gb(0), gb(lim) - 0.7, gw, wx.TRACK)
        c.arc(cx, cy, gr, gb(lim) + 0.7, gb(top), gw, wx.mix(wx.AMBER, wx.CARD, 0.80))
    else:
        c.arc(cx, cy, gr, gb(0), gb(top), gw, wx.TRACK)
    if v is not None:
        col = P.level_colour(d.obstruction_level) if d.obstruction_level in ("warn", "crit") else wx.SOFT
        c.arc(cx, cy, gr, gb(0), max(gb(v), gb(0) + 1.6), gw, col, caps=True)
    if 0 < lim < top:
        c.line([wx.pol(cx, cy, gr - gw * 1.3, gb(lim)), wx.pol(cx, cy, gr + gw * 1.3, gb(lim))], wx.AMBER, width=2.5)
    ls = max(12, R * 0.07)
    for i in range(5):
        val = top * i / 4
        px, py = wx.pol(cx, cy, gr + gw * 0.5 + ls * 1.3, gb(val))
        c.text(px, py, f"{val:g}", ls, wx.mix(wx.AMBER, wx.LABEL, 0.25) if val == lim > 0 else wx.DIM, anchor="mm")


def scale_bar(c: wx.C, x: float, y: float, w: float, v: float | None, vmax: float, col: P.RGB, limit: float = 0.0,
              peak: float | None = None, hbar: float = 10) -> None:
    """Fixed-scale bar: value fill, limit (amber zone and tick) and peak tick, five labelled ticks."""
    c.rect(x, y, w, hbar, wx.TRACK, r=hbar / 2)
    lx = x + min(limit, vmax) / vmax * w
    if limit > 0 and limit < vmax:
        c.rect(lx, y, x + w - lx, hbar, wx.mix(wx.AMBER, wx.CARD, 0.70), r=hbar / 2)
    if v is not None and v > 0:
        c.rect(x, y, max(hbar, min(v, vmax) / vmax * w), hbar, col, r=hbar / 2)
    if peak is not None:
        px = x + min(peak, vmax) / vmax * w
        c.line([(px, y - 5), (px, y + hbar + 5)], wx.SOFT, width=2, round_cap=False)
    if limit > 0 and limit < vmax:
        c.line([(lx, y - 6), (lx, y + hbar + 6)], wx.AMBER, width=2.5, round_cap=False)
    parts = 3 if vmax % 300 == 0 else 4
    for i in range(parts + 1):
        t = vmax * i / parts
        anchor = "ls" if i == 0 else "rs" if t >= vmax else "ms"
        c.text(x + t / vmax * w, y + hbar + 20, f"{t:g}", 13,
               wx.mix(wx.AMBER, wx.LABEL, 0.25) if t == limit > 0 else wx.DIM, anchor=anchor)


def outage_bar(c: wx.C, x: float, y: float, w: float, hbar: float, outages: Sequence[SM.Outage]) -> None:
    """The last 24 h as one bar; an outage is a red block (at least 4 units) with a notch above it."""
    c.rect(x, y, w, hbar, wx.mix(wx.GOOD, wx.CARD, 0.78), r=4)
    for o in outages:
        x0 = x + w * (1 - min(o.ago, SM.DAY) / SM.DAY)
        ww = max(4, w * min(o.dur, o.ago or o.dur) / SM.DAY)
        x0 = max(x, min(x0, x + w - ww))
        c.rect(x0, y, ww, hbar, wx.RED)
        c.poly([(x0 + ww / 2, y - 3), (x0 + ww / 2 - 6, y - 12), (x0 + ww / 2 + 6, y - 12)], wx.RED)
    for hh in (24, 18, 12, 6, 0):
        tx = x + w * (1 - hh / 24)
        c.line([(tx, y + hbar), (tx, y + hbar + 6)], wx.DIM, width=1.2, round_cap=False)
        c.text(tx, y + hbar + 24, "now" if hh == 0 else f"−{hh} h", 13, wx.SOFT if hh == 0 else wx.DIM,
               anchor="rs" if hh == 0 else "ls" if hh == 24 else "ms")


# ---------------------------------------------------------------- page cards
def _wrap(c: wx.C, s: str, size: float, room: float) -> list[str]:
    """At most two lines; the second is cut with an ellipsis."""
    words = s.split()
    n = len(words)
    while n > 1 and c.tw(" ".join(words[:n]), size) > room:
        n -= 1
    rest = " ".join(words[n:])
    return [P.fit(c, " ".join(words[:n]), size, room), *([P.fit(c, rest, size, room)] if rest else [])]


def _state_block(c: wx.C, x: float, y: float, room: float, d: SM.Dish) -> None:
    P.sev_glyph(c, x + 23, y + 23, 46, d.link_level)
    word = "UNKNOWN" if d.reason else d.state.upper()
    size = min(34.0, 34.0 * room / max(1.0, c.tw(word, 34, True)))        # the word is never cut
    c.text(x, y + 88, word, size, _state_colour(d.link_level), bold=True)
    yy = y + 118
    if d.reason:
        for line in _wrap(c, d.reason, 19, room):
            c.text(x, yy, line, 19, wx.SOFT)
            yy += 26
    elif d.state == "connected":
        if d.uptime is not None:
            c.text(x, yy, f"up {SM.fmt_uptime(d.uptime)}", 19, wx.LABEL)
    else:
        if d.cause:
            c.text(x, yy, P.fit(c, f"cause: {d.cause}", 19, room), 19, wx.SOFT)
            yy += 26
        if d.for_s is not None:
            c.text(x, yy, f"for {SM.fmt_dur(d.for_s)}", 19, wx.LABEL)


def sky_card(c: wx.C, x: float, y: float, w: float, h: float, d: SM.Dish) -> None:
    P.card(c, x, y, w, h, "Link and sky", level="unknown" if d.reason else d.level)
    dome(c, x + 256, y + 262, 164, d)
    bx = x + 512
    room = x + w - 24 - bx
    _state_block(c, bx, y + 58, room, d)
    c.line([(bx, y + 222), (x + w - 24, y + 222)], wx.CARD_EDGE, width=1.5, round_cap=False)
    v = d.obstruction
    c.caps(bx, y + 254, "Sky blocked", 15)
    c.value(bx, y + 350, SM.fmt_pct(v), "%" if v is not None else "", 96, fill=_value_colour(d, d.obstruction_level, v),
            usize=36)
    if d.obstruction_warn > 0:
        c.text(bx, y + 380, f"limit {d.obstruction_warn:g} %", 17, wx.LABEL)
    if d.obstructed_now is None:
        P.badge(c, bx, y + 416, "unknown", "unknown", 15, solid=False)
    elif d.obstructed_now:
        P.badge(c, bx, y + 416, "crit", "blocked now", 15)
    else:
        P.badge(c, bx, y + 416, "ok", "clear now", 15, solid=False)


def throughput_card(c: wx.C, x: float, y: float, w: float, h: float, d: SM.Dish) -> None:
    P.card(c, x, y, w, h, "Throughput", "Mbit/s · now")
    off = d.state != "connected"
    for down, top, label in ((True, y + 62, "Download"), (False, y + 304, "Upload")):
        col = DOWN_C if down else UP_C
        v = d.down if down else d.up
        seen = [s for s in ((p.down if down else p.up) for p in d.samples) if s is not None]
        peak = max(seen) if seen and not d.reason else None
        dim = off or v is None
        flow_arrow(c, x + 56, top + (80 if down else 62), 64 if down else 48, down, wx.UNKNOWN if dim else col)
        c.caps(x + 104, top + (20 if down else 22), label, 15, wx.LABEL)
        c.text(x + 98, top + (146 if down else 112), SM.fmt_rate(v, not down), 136 if down else 88,
               wx.UNKNOWN if dim else wx.TXT)
        if peak is not None:
            c.caps(x + w - 28, top + (50 if down else 38), "peak 1 h", 13, wx.LABEL, anchor="r")
            c.text(x + w - 28, top + (88 if down else 76), SM.fmt_rate(peak), 36, wx.SOFT, anchor="rs")
            c.text(x + w - 28, top + (146 if down else 112), f"avg {SM.fmt_rate(sum(seen) / len(seen))}", 19, wx.LABEL,
                   anchor="rs")
        vmax = _nice(max(v or 0.0, peak or 0.0), 300.0 if down else 40.0, 300.0 if down else 40.0)
        scale_bar(c, x + 32, top + (172 if down else 134), w - 64, v, vmax, col, peak=peak)
        if down:
            c.line([(x + 24, y + 290), (x + w - 24, y + 290)], wx.CARD_EDGE, width=1.5, round_cap=False)


def quality_card(c: wx.C, x: float, y: float, w: float, h: float, d: SM.Dish) -> None:
    levels = [d.latency_level, d.loss_level]
    level = "unknown" if d.reason else P.worst(levels)
    P.card(c, x, y, w, h, "Latency", "ms · to the network", level=level if level != "info" else "ok")
    c.line([(x + 24, y + 250), (x + w - 24, y + 250)], wx.CARD_EDGE, width=1.5, round_cap=False)
    c.caps(x + 22, y + 282, "Packet loss", 15)
    c.caps(x + w - 20, y + 282, "% of pings · now", 13, wx.DIM, anchor="r", bold=False)
    rows = ((d.latency, d.latency_level, d.latency_warn, "high", "no ping", 200.0, 200.0, LAT_C),
            (d.loss, d.loss_level, d.loss_warn, "lossy", "unknown", 20.0, 100.0, wx.SOFT))
    for n, (v, lv, lim, bad, none, vmin, step, col) in enumerate(rows):
        base = y + (168 if n == 0 else 404)
        shown = "–" if v is None else f"{v:.0f}" if n == 0 else SM.fmt_pct(v)
        c.text(x + 28, base, shown, 112, _value_colour(d, lv, v))
        by = base - 72
        if v is None:
            P.badge(c, x + w - 24, by, "unknown", "unknown" if d.reason else none, 15, anchor="r", solid=False)
        elif lv in ("warn", "crit"):
            P.badge(c, x + w - 24, by, lv, bad, 15, anchor="r")
        elif lim > 0:
            P.badge(c, x + w - 24, by, "ok", "ok", 15, anchor="r", solid=False)
        if lim > 0:
            c.text(x + w - 28, base, f"limit {lim:g}", 19, wx.LABEL, anchor="rs")
        vmax = _nice(max(v or 0.0, lim), vmin, step)
        scale_bar(c, x + 32, base + 26, w - 64, v, vmax, wx.AMBER if lv in ("warn", "crit") else col, limit=lim)


def _segments(samples: Sequence[SM.Sample], get: Callable[[SM.Sample], float | None]) -> list[list[tuple[float, float]]]:
    """Runs of ``(x, value)`` without a missing value or a gap in time."""
    out: list[list[tuple[float, float]]] = []
    run: list[tuple[float, float]] = []
    for s in samples:
        v = get(s)
        if v is None or not s.joined:
            if run:
                out.append(run)
            run = []
        if v is not None:
            run.append((s.x, v))
    if run:
        out.append(run)
    return out


def history_card(c: wx.C, x: float, y: float, w: float, h: float, d: SM.Dish) -> None:
    P.card(c, x, y, w, h, "Last hour", f"one sample per poll ({d.interval} s) · now at the right")
    px0, px1 = x + 178, x + w - 216

    def X(f: float) -> float:
        return px0 + (px1 - px0) * min(1.0, max(0.0, f))

    y_top, y_mid, y_bot = y + 62, y + 186, y + 232       # throughput: down above y_mid, up below
    yl0, yl1 = y + 256, y + 322                            # latency band
    yo0, yo1 = y + 340, y + 366                            # loss ticks
    yax = y + 374
    downs = [s.down for s in d.samples if s.down is not None]
    ups = [s.up for s in d.samples if s.up is not None]
    lats = [s.latency for s in d.samples if s.latency is not None]
    dmax = _nice(max(downs, default=0.0), 300.0, 300.0)
    umax = _nice(max(ups, default=0.0), 40.0, 40.0)
    lmax = _nice(max(max(lats, default=0.0), d.latency_warn * 1.2), 150.0, 150.0)
    for m in (60, 45, 30, 15, 0):
        gx = X((60 - m) / 60)
        c.line([(gx, y_top), (gx, yax)], wx.GRID, width=1, round_cap=False)
        c.text(gx, yax + 22, "now" if m == 0 else f"−{m} min", 14, wx.SOFT if m == 0 else wx.DIM,
               anchor="rs" if m == 0 else "ms", bold=m == 0)
    c.rect(px0, yl0, px1 - px0, yl1 - yl0, wx.mix(wx.CARD, wx.BG, 0.35))
    spans = [(X(a), max(3.0, X(b) - X(a))) for a, b in d.bands]
    for xa, ww in spans:
        xa = min(xa, px1 - ww)
        c.rect(xa, y_top, ww, yax - y_top, wx.mix(wx.RED, wx.CARD, 0.84))
        c.rect(xa, y_top, ww, 5, wx.RED)
    for i in range(1, 4):
        v = dmax * i / 3
        gy = y_mid - v / dmax * (y_mid - y_top)
        c.line([(px0, gy), (px1, gy)], wx.GRID, width=1, round_cap=False)
        c.text(px0 - 8, gy + 5, f"{v:g}", 12, wx.DIM, anchor="rs")
    c.text(px0 - 8, y_bot + 4, f"{umax:g}", 12, wx.DIM, anchor="rs")
    for get, top, end, col, fill in ((lambda s: s.down, dmax, y_top, DOWN_C, wx.mix(DOWN_C, wx.CARD, 0.72)),
                                     (lambda s: s.up, umax, y_bot, UP_C, wx.mix(UP_C, wx.CARD, 0.70))):
        for seg in _segments(d.samples, get):
            pts = [(X(fx), y_mid + min(v, top) / top * (end - y_mid)) for fx, v in seg]
            if len(pts) > 1:
                c.poly([(pts[0][0], y_mid), *pts, (pts[-1][0], y_mid)], fill)
                c.line(pts, col, width=2.2, round_cap=False)
            else:
                c.circle(*pts[0], 1.8, fill=col)
    c.line([(px0, y_mid), (px1, y_mid)], AXIS, width=1.2, round_cap=False)
    if d.latency_warn > 0:
        ylim = yl1 - d.latency_warn / lmax * (yl1 - yl0)
        xx = px0
        while xx < px1:
            c.line([(xx, ylim), (min(px1, xx + 8), ylim)], wx.mix(wx.AMBER, wx.CARD, 0.3), width=1.5, round_cap=False)
            xx += 14
        c.text(px0 - 8, ylim + 5, f"{d.latency_warn:g}", 12, wx.mix(wx.AMBER, wx.LABEL, 0.25), anchor="rs")
    else:
        c.text(px0 - 8, yl0 + 10, f"{lmax:g}", 12, wx.DIM, anchor="rs")
    c.text(px0 - 8, yl1 + 4, "0", 12, wx.DIM, anchor="rs")
    for seg in _segments(d.samples, lambda s: s.latency):
        pts = [(X(fx), yl1 - min(v, lmax) / lmax * (yl1 - yl0)) for fx, v in seg]
        if len(pts) > 1:
            c.line(pts, LAT_C, width=2.2, round_cap=False)
        else:
            c.circle(*pts[0], 1.8, fill=LAT_C)
    c.line([(px0, yo1), (px1, yo1)], AXIS, width=1.2, round_cap=False)
    for s in d.samples:
        v = s.loss
        if v is not None and v >= 0.5:
            hh = max(4, min(v, 20.0) / 20.0 * (yo1 - yo0))
            col = wx.RED if v >= 100 else wx.AMBER if d.loss_warn > 0 and v >= d.loss_warn else wx.SOFT
            c.line([(X(s.x), yo1), (X(s.x), yo1 - hh)], col, width=3, round_cap=False)
    if not d.samples:
        c.text((px0 + px1) / 2, y_top + 66, "no samples in the last hour", 19, wx.DIM, anchor="ms")
    elif d.bands and d.bands[-1][1] >= 0.999 and d.state != "connected" and spans[-1][1] >= 90:
        c.text(px1 - spans[-1][1] / 2, y_top + 30, "LINK DOWN", 13, wx.RED, anchor="ms", bold=True)
    # row labels at the left
    lx = x + 22
    flow_arrow(c, lx + 8, y + 112, 18, True, DOWN_C)
    c.text(lx + 24, y + 118, "Down", 17, wx.SOFT, bold=True)
    c.text(lx + 24, y + 138, "Mbit/s", 12, wx.DIM)
    flow_arrow(c, lx + 8, y + 208, 18, False, UP_C)
    c.text(lx + 24, y + 214, "Up", 17, wx.SOFT, bold=True)
    c.line([(lx, y + 284), (lx + 16, y + 284)], LAT_C, width=3)
    c.text(lx + 24, y + 290, "Latency", 17, wx.SOFT, bold=True)
    c.text(lx + 24, y + 310, "ms", 12, wx.DIM)
    c.line([(lx + 8, y + 362), (lx + 8, y + 346)], wx.SOFT, width=3, round_cap=False)
    c.text(lx + 24, y + 360, "Loss", 17, wx.SOFT, bold=True)
    # readouts at the right
    rx = px1 + 22
    c.line([(px1, y_top), (px1, yax)], wx.SOFT, width=1.5, round_cap=False)
    off = d.state != "connected"
    c.value(rx, y + 126, SM.fmt_rate(d.down), "down", 40, fill=wx.UNKNOWN if off or d.down is None else DOWN_C, usize=16)
    if downs:
        c.text(rx, y + 150, f"peak {max(downs):.0f}  ·  avg {sum(downs) / len(downs):.0f}", 14, wx.LABEL)
    c.value(rx, y + 218, SM.fmt_rate(d.up, True), "up", 30, fill=wx.UNKNOWN if off or d.up is None else UP_C, usize=16)
    c.value(rx, y + 296, "–" if d.latency is None else f"{d.latency:.0f}", "ms", 30,
            fill=wx.UNKNOWN if d.latency is None else LAT_C, usize=16)
    if lats:
        c.text(rx, y + 318, f"min {min(lats):.0f}  ·  max {max(lats):.0f}", 14, wx.LABEL)
    c.value(rx, y + 364, SM.fmt_pct(d.loss), "% loss", 30,
            fill=wx.UNKNOWN if d.loss is None else P.level_colour(d.loss_level) if d.loss_level in ("warn", "crit")
            else wx.SOFT, usize=16)


def outages_card(c: wx.C, x: float, y: float, w: float, h: float, d: SM.Dish) -> None:
    outs = d.outages
    P.card(c, x, y, w, h, "Outages · 24 h", "seen by ttywall", level="unknown" if d.reason else "ok")
    if outs is None:
        P.sev_glyph(c, x + 42, y + 82, 36, "unknown")
        c.text(x + 72, y + 91, P.fit(c, f"unknown: {d.reason}", 24, w - 96), 24, wx.SOFT)
    else:
        c.value(x + 24, y + 92, f"{len(outs)}", "outage" if len(outs) == 1 else "outages", 52, usize=19,
                fill=wx.TXT if len(outs) <= 1 else wx.AMBER)
        c.text(x + w - 24, y + 92, f"{SM.fmt_dur(d.outage_seconds)} down", 24, wx.SOFT, anchor="rs")
        outage_bar(c, x + 24, y + 124, w - 48, 22, outs)
        yy = y + 204
        for o in outs[:3]:
            c.rect(x + 24, yy - 15, 5, 20, wx.RED if o.now else wx.mix(wx.RED, wx.CARD, 0.45), r=2)
            c.text(x + 40, yy, "now" if o.now else SM.fmt_ago(o.ago), 17, wx.RED if o.now else wx.SOFT, bold=o.now)
            tw = c.text(x + 222, yy, SM.fmt_dur(o.dur), 17, wx.TXT)
            c.text(x + w - 24, yy, P.fit(c, o.cause, 17, w - 24 - 222 - tw - 16), 17, wx.LABEL, anchor="rs")
            yy += 28
        if len(outs) > 3:
            c.text(x + 40, yy - 2, f"+ {len(outs) - 3} earlier", 14, wx.DIM)
    c.line([(x + 24, y + 296), (x + w - 24, y + 296)], wx.CARD_EDGE, width=1.5, round_cap=False)
    c.caps(x + 22, y + 324, "Dish alerts", 15)
    if len(d.alerts) > 2:
        c.caps(x + w - 20, y + 324, f"+{len(d.alerts) - 2} more", 13, wx.DIM, anchor="r", bold=False)
    if d.reason or not d.alerts:
        P.sev_glyph(c, x + 36, y + 352, 20, "unknown" if d.reason else "ok")
        c.text(x + 58, y + 358, "unknown" if d.reason else "none", 18, wx.LABEL)
    half = (w - 48) / 2
    for i, (lv, label) in enumerate(d.alerts[:2]):
        ax = x + 24 + i * half
        P.sev_glyph(c, ax + 12, y + 352, 22, lv)
        warn = lv in ("warn", "crit")
        c.text(ax + 34, y + 358, P.fit(c, label, 17, half - 42, warn), 17, P.level_colour(lv) if warn else wx.SOFT,
               bold=warn)
    line = [f"up {SM.fmt_uptime(d.uptime)}" if d.uptime is not None else "",
            f"hardware {d.hardware}" if d.hardware else "", f"software {d.software}" if d.software else ""]
    c.text(x + 24, y + h - 16, P.fit(c, "  ·  ".join(p for p in line if p), 13, w - 48), 13, wx.DIM)


# ---------------------------------------------------------------- the page
def _alarms(d: SM.Dish) -> list[tuple[str, str]]:
    if d.reason:
        return [("unknown", d.reason)]
    out = []
    if d.link_level in ("warn", "crit", "unknown"):
        out.append((d.link_level, d.state + (f": {d.cause}" if d.cause else "")))
    if d.obstruction_level in ("warn", "crit") and d.obstruction is not None:
        out.append((d.obstruction_level, f"sky {d.obstruction:.1f} % blocked"))
    if d.loss_level in ("warn", "crit") and d.loss is not None:
        out.append((d.loss_level, f"loss {d.loss:.0f} %"))
    if d.latency_level in ("warn", "crit") and d.latency is not None:
        out.append((d.latency_level, f"ping {d.latency:.0f} ms"))
    out += [a for a in d.alerts if a[0] in ("warn", "crit", "unknown")]
    return sorted(out, key=lambda a: SM.ORDER.get(a[0], 5))


def _strip(d: SM.Dish) -> str:
    if d.reason:
        return f"LINK unknown: {d.reason}"
    if d.state == "connected":
        s = "LINK connected"
        if d.down is not None:
            s += f"  {d.down:.0f}/{SM.fmt_rate(d.up)} Mbit/s"
        if d.latency is not None:
            s += f"  PING {d.latency:.0f} ms"
        if d.loss is not None:
            s += f"  LOSS {SM.fmt_pct(d.loss)} %"
    else:
        s = f"LINK {d.state}" + (f" ({d.cause})" if d.cause else "")
    if d.obstruction is not None:
        s += f"  SKY {SM.fmt_pct(d.obstruction)} % blocked"
    if d.outages is not None:
        s += f"  OUTAGES 24h {len(d.outages)} / {SM.fmt_dur(d.outage_seconds)}"
    return s


class StarlinkScene(P.PageScene):
    """``graphics: {scene: starlink, source, title, ...}`` (``core/starlinkopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h",
                 **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format = title, tz, hour_format

    def model(self, view: Any, t: float) -> tuple[SM.Dish, str, str, str]:
        now = datetime.fromtimestamp(t, zone(self.tz))
        return (SM.dish(view, t), clock_text(now, self.hour_format), now.strftime("%A"),
                f"{now.day} {now.strftime('%B %Y')}")

    def draw(self, c: wx.C, model: tuple[SM.Dish, str, str, str]) -> None:
        d, clock, weekday, date = model
        P.header(c, self.title or "Starlink", clock, weekday, date, live=not d.reason,
                 live_word="" if not d.reason else "no data" if d.reason != "data is stale" else "stale",
                 info=f"dish status · polled every {d.interval} s", strip=_strip(d), alarms=_alarms(d))
        sky_card(c, 32, 124, 760, 486, d)
        throughput_card(c, 808, 124, 560, 486, d)
        quality_card(c, 1384, 124, 504, 486, d)
        history_card(c, 32, 626, 1240, 414, d)
        outages_card(c, 1288, 626, 600, 414, d)
        P.footer(c, "history is kept in memory since the server started  ·  outages are those ttywall has seen")


# ---------------------------------------------------------------- the box
def _box_state(c: wx.C, x: float, y: float, w: float, d: SM.Dish, alert: bool) -> None:
    """Glyph, state word and, when there is room, the uptime or the cause at the right; ``alert``: a dish alert that
    is a problem goes there instead (the row of the alerts is not shown)."""
    P.sev_glyph(c, x + 20, y - 14, 40, d.link_level)
    word = "UNKNOWN" if d.reason else d.state.upper()
    ww = c.text(x + 52, y, P.fit(c, word, 38, w - 52, True), 38, _state_colour(d.link_level), bold=True)
    note = d.reason or (f"cause: {d.cause}" if d.state != "connected" and d.cause else
                        f"up {SM.fmt_uptime(d.uptime)}" if d.state == "connected" and d.uptime is not None else "")
    room = w - 52 - ww - 24
    if alert and d.alerts and d.alerts[0][0] in ("warn", "crit") and room > 80:
        lv, label = d.alerts[0]
        P.sev_glyph(c, x + w - 10, y - 8, 18, lv)
        c.text(x + w - 26, y - 2, P.fit(c, label, 17, room - 26, True), 17, P.level_colour(lv), anchor="rs", bold=True)
    elif note and room > 80:
        c.text(x + w, y - 2, P.fit(c, note, 17, room), 17, wx.LABEL, anchor="rs")


def _box_speeds(c: wx.C, x: float, y: float, w: float, d: SM.Dish) -> None:
    """``y`` = top of the row, 150 units high."""
    off = d.state != "connected"
    k = min(1.0, w / 552)
    ux = x + w * 0.65
    for down, x0, v in ((True, x, d.down), (False, ux, d.up)):
        dim = off or v is None
        col = wx.UNKNOWN if dim else DOWN_C if down else UP_C
        label = "down · Mbit/s" if down else "up · Mbit/s"
        if down:
            flow_arrow(c, x0 + 22 * k, y + 82, 50 * k, True, col)
            c.caps(x0 + 62 * k, y + 18, label, 14, wx.LABEL)
            size = 118 * k
            s = SM.fmt_rate(v)
            size = min(size, size * (ux - x0 - 76 * k) / max(1.0, c.tw(s, size)))
            c.text(x0 + 56 * k, y + 126, s, size, wx.UNKNOWN if dim else wx.TXT)
        else:
            flow_arrow(c, x0 + 14 * k, y + 40, 30 * k, False, col)
            c.caps(x0 + 36 * k, y + 46, "up" if k < 0.8 else label, 14, wx.LABEL)
            s = SM.fmt_rate(v, True)
            size = min(64 * k, 64 * k * (x + w - x0) / max(1.0, c.tw(s, 64 * k)))
            c.text(x0, y + 126, s, size, wx.UNKNOWN if dim else wx.TXT)


def box_picture(d: SM.Dish, w: int, h: int) -> Image.Image:
    """The picture of a ``starlink.status`` box of ``w`` x ``h`` pixels. The design is 960 x 540; a wider or taller box
    centres it, a small one drops the dome and then the lower rows."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 230))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    level = "unknown" if d.reason else min((d.level, d.loss_level, d.latency_level, *(a[0] for a in d.alerts)),
                                          key=lambda s: SM.ORDER.get(s, 5))
    P.card(c, 4, 4, rw - 8, rh - 8, level="ok" if level == "info" else level)
    title = rh >= 330
    full = rw >= 860 and rh >= 500
    if title:
        c.caps(24, 38, "Starlink", 17, wx.SOFT)
        if rw >= 560:
            c.caps(rw - 24, 38, "dish status", 13, wx.DIM, anchor="r", bold=False)
    top = 56.0 if title else 6.0
    if full:
        cw = 552.0
        ox = max(0.0, (rw - 960) / 2)
        dy = max(0.0, (rh - 540) / 2)
        cx, cy, R = ox + 186, dy + 262, 118
        dome(c, cx, cy, R, d)
        c.value(cx, cy + R + 104, SM.fmt_pct(d.obstruction), "% of sky blocked", 44,
                fill=_value_colour(d, d.obstruction_level, d.obstruction), usize=18, anchor="m")
        bx = ox + 384
    else:
        cw = min(700.0, rw - 48)
        bx = (rw - cw) / 2
        dy = 0.0
    # rows of the right column: (height, draw(y)); those that do not fit are left out
    rows: list[tuple[float, Callable[[float], None]]] = [(68, lambda y: _box_state(c, bx, y + 48, cw, d, len(shown) < 5)),
                                                        (150, lambda y: _box_speeds(c, bx, y, cw, d))]

    def stats(y: float) -> None:
        c.line([(bx, y + 4), (bx + cw, y + 4)], wx.CARD_EDGE, width=1.5, round_cap=False)
        outs = d.outages
        cells = [("Latency", "–" if d.latency is None else f"{d.latency:.0f}", "ms",
                  _value_colour(d, d.latency_level, d.latency)),
                 ("Loss", SM.fmt_pct(d.loss), "%", _value_colour(d, d.loss_level, d.loss))]
        if not full:
            cells.append(("Blocked", SM.fmt_pct(d.obstruction), "%",
                          _value_colour(d, d.obstruction_level, d.obstruction)))
        cells.append(("Outages 24 h", "–" if outs is None else f"{len(outs)}",
                      "" if outs is None or not full else SM.fmt_dur(d.outage_seconds),
                      wx.UNKNOWN if outs is None else wx.TXT))
        step = [0.0, 190.0, 360.0] if full else [i * cw / len(cells) for i in range(len(cells))]
        for i, (label, v, unit, col) in enumerate(cells):
            room = (step[i + 1] if i + 1 < len(step) else cw) - step[i] - 12
            if not full and i == len(cells) - 1:
                label = "Outages"
            k = min(1.0, room / max(1.0, c.tw(v, 52) + c.tw(unit, 20) + 4))
            c.caps(bx + step[i], y + 36, label, 14 if full else 13)
            c.value(bx + step[i], y + 92, v, unit, 52 * k, usize=20 * k, fill=col)

    def bar(y: float) -> None:
        if d.outages is None:
            c.text(bx, y + 34, P.fit(c, f"outages unknown: {d.reason}", 17, cw), 17, wx.LABEL)
        else:
            outage_bar(c, bx, y + 16, cw, 18, d.outages)

    def alert(y: float) -> None:
        cy_ = y + 24
        if d.reason or not d.alerts:
            P.sev_glyph(c, bx + 10, cy_, 18, "unknown" if d.reason else "ok")
            c.text(bx + 28, cy_, "dish alerts unknown" if d.reason else "no dish alerts", 15, wx.LABEL, anchor="lm")
            return
        lv, label = d.alerts[0]
        used = P.badge(c, bx, cy_, lv, label, 14)
        if len(d.alerts) > 1:
            c.text(bx + used + 14, cy_, f"+{len(d.alerts) - 1} more", 15, wx.LABEL, anchor="lm")

    rows += [(116, stats), (74, bar), (40, alert)]
    avail = rh - top - 6
    total, shown = 0.0, []
    for height, draw in rows:
        if total + height > avail:
            break
        total += height
        shown.append((height, draw))
    y = dy + 64 if full else top + max(0.0, (avail - total) / 2)
    for height, draw in shown:
        draw(y)
        y += height
    return c.done(w, h)
