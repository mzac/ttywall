"""The satellites page (#744, docs/design/new-graphics.md): the graphics page ``graphics: {scene: satellites}``
(``SatellitesScene``) and the picture of a ``satellites.sky`` pixel box (``box_picture``). A sky plot with the pass in
progress and a countdown, the next passes on a time lane and the world map (``worldmap.py``) with day and night. All
values come from ``render/satmodel.py``. Pillow only, no I/O.

The observer's position is secret and unknown here: the sky plot is made of azimuth and elevation, and everything on the
map is centred on a satellite or the sun.

The countdown ticks once a second, so the page is made of parts (header, sky card, hero number, table, map, footer)
that are drawn again only when their own values change."""
from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any, Callable, Hashable, Sequence

from PIL import Image

from ttywall.render import satmodel as SM
from ttywall.render import transitmodel as TM
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.worldmap import COAST, WorldMap

log = logging.getLogger(__name__)

PATH = P.CYAN                                   # the pass that matters now
PLOT_BG = wx.mix(wx.CARD, wx.BG, 0.5)
MAP_HALO = (12, 16, 22)
ARC_OTHER = (92, 128, 160)
ARC_NEXT = (104, 116, 140)
LANE_BAR = (132, 144, 166)
ROW_BAND = (22, 28, 38)
RE_KM = 6371.0
POINTS8 = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
MAX_ROWS = 6
MAX_SKY_LABELS = 8
MAX_MAP_LABELS = 18
Box = tuple[float, float, float, float]


def compass(az: float) -> str:
    return POINTS8[int((az % 360 + 22.5) // 45) % 8]


def fmt_in(minutes: int) -> str:
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d}"


def _hits(b: Box, others: Sequence[Box]) -> bool:
    return any(b[0] < o[2] and b[2] > o[0] and b[1] < o[3] and b[3] > o[1] for o in others)


def fit_size(c: wx.C, text: str, size: float, room: float, bold: bool = False, least: float = 0.7
             ) -> tuple[str, float]:
    """``text`` and the size to draw it with in ``room``: first smaller (down to ``least``), then cut."""
    w = c.tw(text, size, bold)
    if w > room:
        small = size * least
        size = max(small, size * room / w)
        while size > small and c.tw(text, size, bold) > room:    # widths do not scale exactly with the size
            size = max(small, size - 0.25)
    return P.fit(c, text, size, room, bold), size


def shortest(c: wx.C, texts: Sequence[str], size: float, room: float) -> tuple[str, float]:
    """``fit_size`` of the first of ``texts`` (longest first) that is not cut; of the last one when all would be."""
    for text in texts:
        out, s = fit_size(c, text, size, room)
        if out == text:
            break
    return out, s


def eye(c: wx.C, x: float, y: float, s: float) -> None:
    """'Visible to the eye': an eye (outline and pupil) centred on (x, y)."""
    top = [(x + s * math.cos(math.pi * (1 - t / 12)), y - s * 0.62 * math.sin(math.pi * t / 12)) for t in range(13)]
    bot = [(x + s * math.cos(math.pi * (t / 12)), y + s * 0.62 * math.sin(math.pi * t / 12)) for t in range(13)]
    c.line(top + bot + [top[0]], wx.SUN, width=max(1.6, s * 0.16), round_cap=False)
    c.circle(x, y, s * 0.3, fill=wx.SUN)


# ---------------------------------------------------------------- sky plot
def smooth(pts: list) -> list:
    """The arc with its inner points averaged twice: the published points are whole degrees, which shows as a zigzag."""
    for _ in range(2):
        pts = pts[:1] + [((a[0] + 2 * b[0] + c[0]) / 4, (a[1] + 2 * b[1] + c[1]) / 4)
                         for a, b, c in zip(pts, pts[1:], pts[2:])] + pts[1:][-1:]
    return pts


def sky(c: wx.C, cx: float, cy: float, r: float, m: SM.Model, labels: bool = True, k: float = 1.0) -> None:
    """Polar sky plot, north up, east right (as the text widget): horizon = rim, zenith = centre. Labels never cover
    one another or a marker: a label without a free place is left out, the pass in progress first."""
    def at(az: float, el: float) -> tuple[float, float]:
        return wx.pol(cx, cy, r * (90.0 - max(0.0, el)) / 90.0, az)

    c.circle(cx, cy, r, fill=PLOT_BG)
    for el in (30, 60):
        c.circle(cx, cy, r * (90 - el) / 90, outline=(44, 53, 70), width=1.5 * k)
    c.line([(cx - r, cy), (cx + r, cy)], (36, 44, 59), width=1.2 * k, round_cap=False)
    c.line([(cx, cy - r), (cx, cy + r)], (36, 44, 59), width=1.2 * k, round_cap=False)
    for b in range(0, 360, 10):
        major = b % 90 == 0
        ln = (14 if major else 9 if b % 30 == 0 else 5) * k
        c.line([wx.pol(cx, cy, r, b), wx.pol(cx, cy, r - ln, b)], wx.SOFT if major else (86, 97, 118),
               width=(2.2 if major else 1.2) * k, round_cap=False)
    c.circle(cx, cy, r, outline=(96, 108, 132), width=2 * k)
    for i, lab in enumerate("NESW"):
        px, py = wx.pol(cx, cy, r + 24 * k, i * 90)
        c.text(px, py, lab, 26 * k, wx.TXT if lab == "N" else wx.SOFT, anchor="mm", bold=True)
    for i, lab in enumerate(("NE", "SE", "SW", "NW")):
        px, py = wx.pol(cx, cy, r + 20 * k, 45 + i * 90)
        c.text(px, py, lab, max(12, 15 * k), wx.DIM, anchor="mm", bold=True)

    solid: list[Box] = []          # text and markers: never covered
    big = "Nothing above the horizon"
    half = c.tw(big, 26 * k) / 2 + 14 * k
    if not any(s.above for s in m.sats):        # its place is taken before any label is put down
        solid.append((cx - half, cy - 52 * k, cx + half, cy + 30 * k))
    lines: list[Box] = []          # paths: avoided while there is another place
    if k >= 0.9:
        for el in (30, 60):
            px, py = wx.pol(cx, cy, r * (90 - el) / 90, 180)
            c.rect(px - 17 * k, py - 9 * k, 34 * k, 18 * k, PLOT_BG)
            c.text(px, py, f"{el}°", 13 * k, wx.LABEL, anchor="mm")
            solid.append((px - 17 * k, py - 9 * k, px + 17 * k, py + 9 * k))

    def inside(b: Box) -> bool:
        return all(math.hypot(qx - cx, qy - cy) < r - 5 * k for qx in (b[0], b[2]) for qy in (b[1], b[3]))

    def place(spots: Sequence[tuple[float, float]], w: float, size: float, strict: bool = False
              ) -> tuple[float, float] | None:
        """The first of the ``(left, top)`` spots where a label is free: (left, baseline), None when there is none."""
        for avoid in (solid + lines,) if strict else (solid + lines, solid):
            for x0, y0 in spots:
                b = (x0 - 4, y0 - 2, x0 + w + 4, y0 + size * 1.25 + 2)
                if inside(b) and not _hits(b, avoid):
                    solid.append(b)
                    return x0, y0 + size * 0.95
        return None

    def around(px: float, py: float, w: float, size: float, gap: float, left_first: bool = False) -> list:
        right, left = (px + gap, py - size * 0.6), (px - gap - w, py - size * 0.6)
        side = [left, right] if left_first else [right, left]
        return side + [(px - w / 2, py + gap), (px - w / 2, py - gap - size * 1.2),
                       (px + gap * 0.7, py + gap * 0.6), (px - gap * 0.7 - w, py + gap * 0.6),
                       (px + gap * 0.7, py - gap * 0.6 - size), (px - gap * 0.7 - w, py - gap * 0.6 - size)]

    def draw_arc(p: SM.Pass, col: tuple, width: float, dash: bool = False, split: int | None = None) -> list:
        pts = smooth([at(a, e) for a, e in p.arc])
        for (xa, ya), (xb, yb) in zip(pts, pts[1:]):
            n = max(1, int(math.hypot(xb - xa, yb - ya) // (7 * k)) + 1)
            for f in (j / n for j in range(n)):
                qx, qy = xa + (xb - xa) * f, ya + (yb - ya) * f
                lines.append((qx - 4 * k, qy - 4 * k, qx + 4 * k, qy + 4 * k))
        if len(pts) < 2:
            return pts
        if split is None:
            P.dashed(c, pts, col, width, 9 * k, 7 * k) if dash else c.line(pts, col, width=width)
        else:
            if split >= 1:
                c.line(pts[:split + 1], wx.mix(col, PLOT_BG, 0.62), width=width)
            if split < len(pts) - 1:
                c.line(pts[split:], col, width=width)
        return pts

    cur, nxt = m.cur, m.nxt
    tilde = "~" if m.stale is not None else ""
    for p in m.passes:
        if p.live and p is not cur:
            draw_arc(p, ARC_OTHER, 2.2 * k)
    next_pts = draw_arc(nxt, ARC_NEXT, 2.0 * k, dash=True) if nxt and labels else []
    cur_pts: list = []
    if cur:
        cur_pts = draw_arc(cur, PATH, 4.5 * k, split=m.progress)
        if len(cur_pts) >= 2:
            a, b = cur_pts[-3 if len(cur_pts) > 2 else -2], cur_pts[-1]
            P.arrow_head(c, b[0], b[1], math.degrees(math.atan2(b[0] - a[0], -(b[1] - a[1]))), 20 * k, PATH)
            c.circle(cur_pts[0][0], cur_pts[0][1], 6 * k, fill=PLOT_BG, outline=wx.mix(PATH, PLOT_BG, 0.45),
                     width=2 * k)
    peak = max(range(len(cur.arc)), key=lambda j: cur.arc[j][1]) if cur and cur.arc else None
    if peak is not None and labels and 1 <= peak < len(cur_pts) - 1:
        dx = cur_pts[peak + 1][0] - cur_pts[peak - 1][0]
        dy = cur_pts[peak + 1][1] - cur_pts[peak - 1][1]
        ln = math.hypot(dx, dy) or 1
        nx, ny = -dy / ln, dx / ln
        px, py = cur_pts[peak]
        c.line([(px - nx * 9 * k, py - ny * 9 * k), (px + nx * 9 * k, py + ny * 9 * k)], wx.TXT, width=2.5 * k)

    ups = [s for s in m.sats if s.above]
    hero = cur.norad if cur else None
    def marker_box(s: SM.Sat) -> Box:
        x, y = at(s.az or 0, s.el or 0)
        rr = (22 if s.norad == hero else 11) * k
        return x - rr, y - rr, x + rr, y + rr

    # the marker of the pass in progress is reserved before its name, the others after it: in a crowded sky its name
    # may cover a dot, never another text
    solid += [marker_box(s) for s in ups if s.norad == hero]
    for s in sorted(ups, key=lambda s: s.norad == hero):
        x, y = at(s.az or 0, s.el or 0)
        is_hero = s.norad == hero
        rr = (11 if is_hero else 8) * k
        if is_hero:
            c.circle(x, y, rr + 9 * k, fill=PLOT_BG, outline=PATH, width=2.5 * k)
        if s.sunlit:
            c.circle(x, y, rr, fill=wx.TXT)
        else:
            c.circle(x, y, rr, fill=PLOT_BG, outline=wx.LABEL, width=2.5 * k)

    def name_label(s: SM.Sat, is_hero: bool) -> None:
        x, y = at(s.az or 0, s.el or 0)
        size = (24 if is_hero else 18) * k
        text = P.fit(c, s.name, size, r * 1.2, is_hero)
        w = c.tw(text, size, is_hero)
        spot = place(around(x, y, w, size, (28 if is_hero else 15) * k, left_first=x > cx + r * 0.25), w, size)
        if spot:
            c.d.text(c.pt(*spot), text, font=c.F(size, is_hero), fill=wx.TXT if is_hero or s.sunlit else wx.SOFT,
                     anchor="ls", stroke_width=c.p(3 * k), stroke_fill=PLOT_BG)

    def small_label(text: str, size: float, col: tuple, spots: Callable[[float], list], strict: bool = False) -> None:
        w = c.tw(text, size)
        spot = place(spots(w), w, size, strict)
        if spot:
            c.halo_text(spot[0], spot[1], text, size, col, PLOT_BG)

    for s in ups:
        if s.norad == hero:
            name_label(s, True)
    solid += [marker_box(s) for s in ups if s.norad != hero]
    if cur and labels and cur.arc:
        for word, when, az in (("rise", cur.rise, cur.arc[0][0]), ("set", cur.set, cur.arc[-1][0])):
            def rim(w: float, az: float = az) -> list:
                out = []
                for depth in (30, 52, 76):
                    for turn in (0, 9, -9, 16, -16):
                        px, py = wx.pol(cx, cy, r - depth * k, az + turn)
                        px -= math.sin(math.radians(az)) * w / 2
                        out.append((px - w / 2, py - 10 * k))
                return out
            small_label(f"{word} {tilde}{when}", 16 * k, wx.SOFT, rim)
        if peak is not None and peak < len(cur_pts):
            px, py = cur_pts[peak]
            small_label(f"max {cur.max_el}°", 17 * k, wx.TXT, lambda w: around(px, py, w, 17 * k, 13 * k, True))
    if labels:
        others = sorted((s for s in ups if s.norad != hero), key=lambda s: -(s.el or 0))
        for s in others[:MAX_SKY_LABELS]:
            name_label(s, False)
    if len(next_pts) >= 2 and nxt:
        def beside(w: float) -> list:
            out = []
            n = len(next_pts)
            for i in (n // 4, n * 3 // 4, n // 2, n // 3, n * 2 // 3, n // 6):
                px, py = next_pts[i]
                out += [(px + 14 * k, py - 9 * k), (px - 14 * k - w, py - 9 * k)]
            return out
        small_label(P.fit(c, f"next: {nxt.name} {tilde}{nxt.rise}", 15 * k, r * 1.2), 15 * k, wx.LABEL, beside, strict=True)
    if not ups:
        c.rect(cx - half, cy - 52 * k, 2 * half, 82 * k, PLOT_BG, r=10 * k)
        c.text(cx, cy - 20 * k, big, 26 * k, wx.LABEL, anchor="ms")
        if nxt:
            c.text(cx, cy + 16 * k, f"next rise {compass(nxt.rise_az)} at {tilde}{nxt.rise}", 19 * k, wx.DIM, anchor="ms")


# ---------------------------------------------------------------- shared text
def countdown(m: SM.Model) -> tuple[str, int]:
    """``(kind, value)`` of the big number: seconds until the pass sets, or minutes until the next one rises."""
    if m.cur:
        return "set", max(0, m.left)
    return "rise", m.nxt.mins if m.nxt else -1


def _number_parts(kind: str, value: int, size: float) -> list[tuple[str, float]]:
    us = size * 0.31
    if kind == "set" and value < 3600:
        return [(f"{value // 60}:{value % 60:02d}", size)]
    mins = value // 60 if kind == "set" else value
    if mins < 60:
        return [(f"{mins}", size), ("min", us)]
    return [(f"{mins // 60}", size), ("h", us), (f"{mins % 60:02d}", size)]


def number_width(c: wx.C, kind: str, value: int, size: float) -> float:
    parts = _number_parts(kind, value, size)
    return sum(c.tw(t, s) for t, s in parts) + size * 0.08 * (len(parts) - 1)


def big_number(c: wx.C, x: float, y: float, kind: str, value: int, size: float, anchor: str = "r") -> float:
    """The number with its unit on the baseline ``y``, ending (``r``) or starting (``l``) at ``x``; returns its width."""
    total = number_width(c, kind, value, size)
    xx = x - total if anchor == "r" else x
    for t, s in _number_parts(kind, value, size):
        c.text(xx, y, t, s, wx.TXT if s == size else wx.LABEL)
        xx += c.tw(t, s) + size * 0.08
    return total


def _no_data(c: wx.C, cx: float, cy: float, level: str, title: str, detail: str, room: float, size: float = 30) -> None:
    P.sev_glyph(c, cx, cy - size * 1.7, size * 1.8, level)
    t, s = fit_size(c, title, size, room, True)
    c.text(cx, cy + size * 0.3, t, s, wx.TXT, anchor="ms", bold=True)
    if detail:
        c.text(cx, cy + size * 1.5, P.fit(c, detail, size * 0.6, room), size * 0.6, wx.LABEL, anchor="ms")


def _sentence(state: str) -> str:
    return state[:1].upper() + state[1:]


def _stale_lines(m: SM.Model) -> tuple[str, str]:
    head = f"Element sets are {m.stale:.1f} days old (limit {m.stale_limit:g}): predicted times drift."
    if m.error:
        parts = ["Last refresh failed" + (f" {fmt_in(m.error_ago)} ago" if m.error_ago is not None else "")
                 + f": {m.error}."]
        if m.retry_in is not None:
            parts.append(f"Next try in {fmt_in(m.retry_in)}.")
        return head, " ".join(parts)
    return head, "Predictions get worse as element sets age."


# ---------------------------------------------------------------- the cards
SKY = (32, 124, 780, 916)
NUMBER = (504, 166, 288, 98)                    # the hero number, drawn over the sky card
NUMBER_ROOM = 276


def sky_card(c: wx.C, m: SM.Model) -> None:
    x, y, w, h = SKY
    if m.state or m.no_location:
        P.card(c, x, y, w, h, level="unknown" if m.state else "ok")
        if m.state:
            _no_data(c, x + w / 2, y + h / 2, "unknown", "No current positions", _sentence(m.state), w - 60)
        else:
            _no_data(c, x + w / 2, y + h / 2, "info", "No passes and no sky plot",
                     "Set the location secret of the source (it is never published).", w - 60)
        return
    P.card(c, x, y, w, h)
    hero = m.cur or m.nxt
    if m.cur:
        c.circle(x + 30, y + 30, 6, fill=PATH)
        c.caps(x + 46, y + 36, "Pass in progress", 16, PATH)
    else:
        c.caps(x + 24, y + 36, "Next pass", 16, wx.LABEL)
    rx = x + w - 26
    left_room = NUMBER[0] - 10 - (x + 24)
    if hero:
        name, size = fit_size(c, hero.name, 46, left_room, True, 0.6)
        c.text(x + 24, y + 92, name, size, wx.TXT, bold=True)
        s = m.sat(hero.norad)
        tilde = "~" if m.stale is not None else ""
        if m.cur and s and s.az is not None:
            line = f"az {s.az}°   el {s.el}°   {s.range} km away"
        elif m.cur:
            line = f"rose {compass(hero.rise_az)} at {tilde}{hero.rise}   sets {compass(hero.set_az)}"
        else:
            line = (f"rises {compass(hero.rise_az)} at {tilde}{hero.rise}   max {hero.max_el}°   "
                    f"sets {compass(hero.set_az)}")
        line, size = fit_size(c, line, 22, left_room)
        c.text(x + 24, y + 130, line, size, wx.SOFT)
        if hero.visible:
            eye(c, x + 38, y + 160, 13)
            c.text(x + 60, y + 167, "visible: dark sky, satellite in sunlight", 18, wx.SUN)
        else:
            c.text(x + 24, y + 167, "not visible to the eye" + ("  (daylight or in Earth's shadow)" if m.cur else ""),
                   18, wx.LABEL)
        c.caps(rx, y + 36, "sets in" if m.cur else "rises in", 16, wx.LABEL, anchor="r")
        note = f"max {hero.max_el}° at {tilde}{hero.peak}" if m.cur else f"lasts {hero.length} min"
        c.text(rx, y + 167, note, 20, wx.SOFT, anchor="rs")
    else:
        c.text(x + 24, y + 92, "No pass ahead", 46, wx.TXT, bold=True)
        c.text(x + 24, y + 130, f"none with a peak of {m.min_el}° or more in the next {m.hours} h", 22, wx.SOFT)
    r = 320
    sky(c, x + w / 2, y + h - 52 - r, r, m)
    by = y + h - 26
    c.text(x + 24, by, f"{m.above}", 52, wx.TXT if m.above else wx.LABEL)
    wn = c.tw(f"{m.above}", 52)
    c.caps(x + 24 + wn + 12, by - 22, "above the", 13, wx.LABEL)
    c.caps(x + 24 + wn + 12, by - 3, "horizon", 13, wx.LABEL)
    lx = x + w - 24
    for i, (lit, text) in enumerate(((True, "in sunlight"), (False, "in Earth's shadow"))):
        yy = y + h - 62 + i * 24
        c.text(lx, yy + 5, text, 15, wx.LABEL, anchor="rs")
        mx = lx - c.tw(text, 15) - 16
        if lit:
            c.circle(mx, yy, 7, fill=wx.TXT)
        else:
            c.circle(mx, yy, 7, fill=wx.CARD, outline=wx.LABEL, width=2.2)


def number_part(c: wx.C, m: SM.Model) -> None:
    x, y, w, h = NUMBER
    c.rect(x, y, w, h, wx.CARD)
    kind, value = countdown(m)
    if value >= 0:
        size = min(108.0, 108.0 * NUMBER_ROOM / number_width(c, kind, value, 108))
        big_number(c, SKY[0] + SKY[2] - 26, SKY[1] + 126, kind, value, size)


def rows_of(m: SM.Model) -> list[list[SM.Pass]]:
    """The passes grouped by satellite, the one with the soonest pass first."""
    by: dict[int, list[SM.Pass]] = {}
    for p in m.passes:
        by.setdefault(p.norad, []).append(p)
    return list(by.values())


def table_height(m: SM.Model) -> int:
    n = min(MAX_ROWS, len(rows_of(m)))
    stale = m.stale is not None and not m.state
    return int(max(396 if not stale else 0, 52 + (70 if stale else 0) + 34 + 50 * n + 14, 916 - 16 - 556))


def passes_card(c: wx.C, m: SM.Model, hours: int, h: int) -> None:
    x, y, w = 828, 124, 1060
    stale = m.stale is not None and not m.state
    groups = rows_of(m)
    shown = groups[:MAX_ROWS]
    note = "bar height = peak elevation"
    if len(groups) > len(shown):
        note += f"  ·  +{len(groups) - len(shown)} more satellites"
    P.card(c, x, y, w, h, f"Next passes  ·  {hours} h", note,
           level="unknown" if m.state else "warn" if stale else "ok")
    top = y + 52
    if stale:
        c.rect(x + 16, top, w - 32, 58, wx.mix(wx.AMBER, wx.CARD, 0.86), r=10)
        P.sev_glyph(c, x + 46, top + 29, 30, "warn")
        head, detail = _stale_lines(m)
        c.text(x + 74, top + 25, P.fit(c, head, 19, w - 110, True), 19, wx.AMBER, bold=True)
        c.text(x + 74, top + 48, P.fit(c, detail, 16, w - 110), 16, wx.SOFT)
        top += 70
    if m.state or m.no_location or not shown:
        if m.state:
            _no_data(c, x + w / 2, (top + y + h) / 2 + 20, "unknown", "Passes unknown", _sentence(m.state), w - 60, 24)
        elif m.no_location:
            _no_data(c, x + w / 2, (top + y + h) / 2 + 20, "info", "No passes without a location",
                     "Set the location secret of the source.", w - 60, 24)
        else:
            _no_data(c, x + w / 2, (top + y + h) / 2 + 20, "info", "No passes ahead",
                     f"none with a peak of {m.min_el}° or more in the next {m.hours} h", w - 60, 24)
        return
    ampm = 46 if any(p.rise.endswith("M") for p in m.passes) else 0       # "11:12 PM": the lane gives up some width
    nx, lx, lw = x + 22, x + 214, 312 - ampm
    r0 = lx + lw + ampm
    cols = {"rise": r0 + 108, "in": r0 + 222, "max": r0 + 304, "path": r0 + 330,
            "vis": x + w - 22}
    hy = top + 24
    c.caps(nx, hy, "satellite", 12, wx.DIM)
    for i in range(5):
        hh = hours * i / 4
        c.text(lx + lw * i / 4, hy, "now" if not i else f"+{hh:g} h", 12, wx.LABEL if not i else wx.DIM, anchor="ms")
    c.caps(cols["rise"], hy, "rise", 12, wx.DIM, anchor="r")
    c.caps(cols["in"], hy, "in", 12, wx.DIM, anchor="r")
    c.caps(cols["max"], hy, "peak", 12, wx.DIM, anchor="r")
    c.caps(cols["path"], hy, "path", 12, wx.DIM)
    c.caps(cols["vis"], hy, "visible", 12, wx.DIM, anchor="r")
    rh = min(50.0, (y + h - 14 - (hy + 10)) / len(shown))
    span = hours * 60
    pre = "~" if stale else ""
    for i, ps in enumerate(shown):
        ry = hy + 10 + i * rh
        p = ps[0]
        mid = ry + rh / 2
        if p.live:
            c.rect(x + 10, ry + 2, w - 20, rh - 4, wx.mix(PATH, wx.CARD, 0.86), r=9)
        elif i % 2 == 0:
            c.rect(x + 10, ry + 2, w - 20, rh - 4, ROW_BAND, r=9)
        name, size = fit_size(c, p.name, 23, lx - nx - 12, p.live, 0.75)
        c.text(nx, mid + 9, name, size, wx.TXT, bold=p.live)
        base = ry + rh - 9
        c.line([(lx, base), (lx + lw, base)], wx.TRACK, width=2, round_cap=False)
        for q in ps:
            if q.start >= span:
                continue
            x0 = lx + lw * max(0, q.start) / span
            x1 = lx + lw * min(span, q.end) / span
            bw = max(7.0, x1 - x0)
            bh = 6 + (rh - 22) * q.max_el / 90.0
            c.rect(x0, base - bh, bw, bh, PATH if q.live else wx.SUN if q.visible else LANE_BAR, r=2.5)
        c.line([(lx, ry + 6), (lx, base + 3)], wx.LABEL, width=1.5, round_cap=False)
        c.text(cols["rise"], mid + 9, f"{pre}{p.rise}", 23, wx.SOFT, anchor="rs")
        if p.live:
            P.badge(c, cols["in"], mid, "info", "now", 15, anchor="r")
        else:
            c.text(cols["in"], mid + 9, fmt_in(p.mins), 23, wx.TXT, anchor="rs")
        high = p.max_el >= 45
        c.text(cols["max"], mid + 9, f"{p.max_el}°", 23, wx.TXT if high else wx.SOFT, anchor="rs", bold=high)
        c.text(cols["path"], mid + 8, f"{compass(p.rise_az)} → {compass(p.set_az)}", 19, wx.SOFT)
        if p.visible:
            eye(c, cols["vis"] - 16, mid, 13)
        else:
            c.text(cols["vis"] - 10, mid + 7, "–", 19, wx.DIM, anchor="ms")
    within = [p for p in m.passes if p.start < span]
    if y + h - (hy + 10 + len(shown) * rh) > 40:
        count = f"{len(within)} passes in the next {hours} h" if not m.cut else f"the next {len(m.passes)} passes"
        c.text(nx, y + h - 20, f"{count} with a peak of {m.min_el}° or more  ·  "
                               f"{sum(1 for p in (m.passes if m.cut else within) if p.visible)} visible to the eye",
               16, wx.LABEL)


def footprint(lat: float, lon: float, alt: float, n: int = 90) -> list[tuple[float, float]]:
    """The circle on the ground from which a satellite at ``alt`` km over (lat, lon) is above the horizon."""
    lam = math.acos(RE_KM / (RE_KM + max(1.0, alt)))
    la0, lo0 = math.radians(lat), math.radians(lon)
    out = []
    for i in range(n + 1):
        b = 2 * math.pi * i / n
        la = math.asin(math.sin(la0) * math.cos(lam) + math.cos(la0) * math.sin(lam) * math.cos(b))
        lo = lo0 + math.atan2(math.sin(b) * math.sin(lam) * math.cos(la0),
                              math.cos(lam) - math.sin(la0) * math.sin(la))
        out.append((math.degrees(la), (math.degrees(lo) + 180) % 360 - 180))
    return out


def _home_boxes(c: wx.C, px: float, py: float) -> list[Box]:
    """What the labels of the satellites keep clear of: the observer's mark and its "You"."""
    return [(px - 14, py - 14, px + 14, py + 14), (px + 15, py - 12, px + 21 + c.tw("You", 17), py + 11)]


def _home_mark(c: wx.C, px: float, py: float) -> None:
    """A green diamond in a ring with "You": unlike the round satellites."""
    r = 7
    c.circle(px, py, r + 6, outline=wx.GOOD, width=2)
    c.poly([(px, py - r), (px + r, py), (px, py + r), (px - r, py)], wx.GOOD)
    c.halo_text(px + r + 11, py + 6, "You", 17, wx.GOOD, MAP_HALO)


def map_card(c: wx.C, m: SM.Model, y: int, h: int, home: tuple[float, float] | None = None) -> None:
    """``home``: the observer, only on a page with ``show_position`` (#775)."""
    x, w = 828, 1060
    P.card(c, x, y, w, h, "Where they are",
           f"day and night at {m.utc_text} UTC" + ("" if home else "  ·  your position is not shown"))
    mx, my, mw, mh = x + 16, y + 48, w - 32, h - 48 - 16
    span = mh / mw * 360.0
    top = min(90.0, span / 2 + 8)
    # with the observer on it, the map has their longitude in the middle: passes near them are never cut at the edge
    wm = WorldMap(c, mx, my, mw, mh, lon0=round(home[1]) if home else 0.0, lat_top=top, lat_bot=top - span)
    wm.base(m.utc)
    sun = wm.sun_mark()
    taken: list[Box] = []          # text, markers, the sun and the legend: never covered
    if sun:
        taken.append((sun[0] - 22, sun[1] - 22, sun[0] + 22, sun[1] + 22))
    here = home if home and wm.inside(*home, 10) else None
    if here:
        taken += _home_boxes(c, *wm.xy(*here))
    hero = m.sat(m.hero)
    if m.state:
        if here:
            _home_mark(c, *wm.xy(*here))
        _map_note(c, mx, my, mw, mh, f"No current positions: {m.state}")
        return
    track = m.track
    legend: list[tuple[str, str]] = []
    if track:
        wm.track(track.back, wx.mix(PATH, COAST, 0.6), 2.0, dash=(3, 6))
        wm.track(track.ahead, PATH, 2.6)
        legend.append(("path", f"{track.name}: path of the next orbit ({track.period / 60:.0f} min)"))
        for i in track.marks:
            a, b = wm.xy(*track.ahead[i]), wm.xy(*track.ahead[i + 1])
            # no arrows where the satellite hardly moves on the map (geostationary)
            if 3 < math.hypot(b[0] - a[0], b[1] - a[1]) < mw / 4 and wm.inside(*track.ahead[i], 12):
                P.arrow_head(c, b[0], b[1], math.degrees(math.atan2(b[0] - a[0], -(b[1] - a[1]))), 15, PATH)
    if hero:
        wm.track(footprint(hero.lat, hero.lon, hero.alt), wx.mix(PATH, wx.CARD, 0.25), 1.6, dash=(8, 6))
        who = "" if track else f"{hero.name}: "
        legend.append(("circle", f"{who}area that can see it now  ·  {hero.alt} km up, {hero.speed:.1f} km/s"))
    if here:                                        # over the paths, under the satellites
        _home_mark(c, *wm.xy(*here))
    shown = [s for s in m.sats if wm.inside(s.lat, s.lon, 8)]
    if len(shown) < len(m.sats):
        legend.append(("", f"{len(m.sats) - len(shown)} more beyond the edge of the map"))
    box: Box | None = None
    if legend:
        lw = min(mw - 16, max(c.tw(t, 14) for _, t in legend) + 66)
        lh = 20 * len(legend) + 10
        lx, ly = mx + 8, my + mh - 8 - lh
        if hero:                                    # never over the satellite the map is about
            px, py = wm.xy(hero.lat, hero.lon)
            if lx - 40 < px < lx + lw + 40 and py > ly - 40:
                lx = mx + mw - 8 - lw
        box = (lx, ly, lx + lw, ly + lh)
        taken.append(box)
    order = sorted(shown, key=lambda s: s.norad != m.hero)
    def marker_box(s: SM.Sat) -> Box:
        px, py = wm.xy(s.lat, s.lon)
        rr = 16 if s.norad == m.hero else 8
        return px - rr, py - rr, px + rr, py + rr

    # as on the sky plot: the name of the satellite the map is about may cover a dot, the other names cover none
    taken += [marker_box(s) for s in order if s.norad == m.hero]
    pending = [marker_box(s) for s in order if s.norad != m.hero]
    for s in order:
        px, py = wm.xy(s.lat, s.lon)
        is_hero = s.norad == m.hero
        rr = 9 if is_hero else 6.5
        if is_hero:
            c.circle(px, py, rr + 7, outline=PATH, width=2.2)
        if s.sunlit:
            c.circle(px, py, rr, fill=wx.TXT, outline=MAP_HALO, width=1.5)
        else:
            c.circle(px, py, rr, fill=MAP_HALO, outline=wx.SOFT, width=2.2)
    labelled = 0
    for s in order:
        if s.norad != m.hero and pending:
            taken += pending
            pending = []
        if labelled >= MAX_MAP_LABELS:
            break
        px, py = wm.xy(s.lat, s.lon)
        is_hero = s.norad == m.hero
        rr, size = (9, 20) if is_hero else (6.5, 16)
        text = P.fit(c, s.name, size, 260, is_hero)
        wt = c.tw(text, size, is_hero)
        spots = [(rr + 11, 6), (-(rr + 11) - wt, 6), (-wt / 2, -rr - 9), (-wt / 2, rr + size + 4),
                 (rr + 4, -rr - 6), (-rr - 4 - wt, -rr - 6), (rr + 4, rr + size), (-rr - 4 - wt, rr + size)]
        if is_hero:
            spots = [(-wt / 2, -rr - 14), (-wt / 2, rr + size + 10)] + spots
        for dx, dy in spots:
            b = (px + dx - 3, py + dy - size, px + dx + wt + 3, py + dy + 5)
            if (b[0] > mx + 3 and b[2] < mx + mw - 3 and b[1] > my + 2 and b[3] < my + mh - 2
                    and not _hits(b, taken)):
                taken.append(b)
                labelled += 1
                c.d.text(c.pt(px + dx, py + dy), text, font=c.F(size, is_hero),
                         fill=wx.TXT if is_hero else wx.SOFT, anchor="ls", stroke_width=c.p(3), stroke_fill=MAP_HALO)
                break
    if box:
        _legend(c, box, legend)


def _legend(c: wx.C, box: Box, legend: Sequence[tuple[str, str]]) -> None:
    lx, ly, x1, y1 = box
    lw = x1 - lx
    c.rect(lx, ly, lw, y1 - ly, MAP_HALO, r=8)
    for i, (kind, text) in enumerate(legend):
        cy = ly + 15 + 20 * i
        if kind == "path":
            c.line([(lx + 10, cy), (lx + 46, cy)], PATH, width=2.6, round_cap=False)
        elif kind == "circle":
            P.dashed(c, [(lx + 10, cy), (lx + 46, cy)], wx.mix(PATH, wx.CARD, 0.25), 1.6, 8, 6)
        c.text(lx + 56, cy + 5, P.fit(c, text, 14, lw - 62), 14, wx.SOFT)


def _map_note(c: wx.C, mx: float, my: float, mw: float, mh: float, text: str) -> None:
    text = P.fit(c, text, 22, mw - 80)
    w = c.tw(text, 22) + 70
    x, y = mx + (mw - w) / 2, my + mh / 2 - 24
    c.rect(x, y, w, 48, MAP_HALO, r=10)
    P.sev_glyph(c, x + 28, y + 24, 26, "unknown", MAP_HALO)
    c.text(x + 52, y + 32, text, 22, wx.SOFT)


def _strip(m: SM.Model) -> str:
    if m.state:
        return m.state.upper()
    out = f"TRACKED {m.tracked}"
    if m.no_location:
        return out + "   NO LOCATION SET: no passes, no look angles"
    out += f"   ABOVE {m.above}"
    for s in [s for s in m.sats if s.above][:3]:
        out += f"   {s.name} az {s.az:03d} el {s.el:02d} {s.range} km"
    if m.nxt:
        out += f"   NEXT {m.nxt.name} {'~' if m.stale is not None else ''}{m.nxt.rise} max {m.nxt.max_el}"
    return out


def _alarms(m: SM.Model) -> list[tuple[str, str]]:
    if m.state:
        return [("unknown", m.state)]
    out: list[tuple[str, str]] = []
    if m.stale is not None:
        out.append(("warn", f"Elements {m.stale:.1f} d old"))
    elif m.error:
        out.append(("info", "Element refresh failed"))
    if m.lost:
        more = f" +{len(m.lost) - 1}" if len(m.lost) > 1 else ""
        out.append(("warn", f"{m.lost[0]}: no position{more}"))
    out += list(m.alerts)
    if m.cur and not any(m.cur.name in text for _, text in m.alerts):
        out.append(("info", f"{m.cur.name} pass now"))
    order = {"crit": 0, "unknown": 1, "warn": 2, "info": 3, "ok": 4}
    return sorted(dict.fromkeys(out), key=lambda a: order.get(a[0], 5))[:4]


def footer_text(m: SM.Model) -> str:
    return (f"Element sets: CelesTrak GP data  ·  positions computed locally (SGP4)  ·  passes with a peak of "
            f"{m.min_el}° or more  ·  visible = Sun more than 6° below your horizon and the satellite in sunlight "
            f"at its peak")


class SatellitesScene(P.PartsScene):
    """``graphics: {scene: satellites, source, title, hours, ...}`` (``core/satopts.py``)."""

    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h", hours: int = 12,
                 show_position: bool = False, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.show_position = bool(show_position)
        self._home: tuple[float, float] | None = None
        self.title, self.tz, self.hour_format, self.hours = title, tz, hour_format, int(hours)

    def set_home(self, home: tuple[float, float] | None) -> None:
        """The observer's position, from process memory (never a fact); kept only when the page shows it."""
        home = home if self.show_position else None
        if home != self._home:
            self._home, self._base = home, None

    def model(self, view: Any, t: float) -> tuple[SM.Model, str, str, str]:
        m = SM.model(view, t, tz=self.tz, hour_format=self.hour_format)
        now = datetime.fromtimestamp(t, TM.zone(self.tz))
        return m, TM.clock_text(now, self.hour_format), now.strftime("%A"), f"{now.day} {now.strftime('%B %Y')}"

    def parts(self, model: tuple[SM.Model, str, str, str]
              ) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        """``(name, rectangle, key, draw)``: a part is drawn again only when its key changes."""
        m, clock, weekday, date = model
        hours = min(self.hours, max(1, m.hours))
        info = []
        if not m.state:
            if m.interval:
                info.append(f"positions every {m.interval} s")
            if m.age is not None:
                info.append(f"element sets {m.stale if m.stale is not None else m.age:.1f} d old")
        head = (self.title or "Satellites", clock, weekday, date, m.state, "  ·  ".join(info), _strip(m),
                tuple(_alarms(m)))

        def draw_head(c: wx.C) -> None:
            P.header(c, head[0], clock, weekday, date, live=not m.state, live_word=m.state, info=head[5],
                     strip=head[6], alarms=head[7])

        ph = table_height(m)
        base = (m.state, m.no_location, m.cur, m.nxt, m.stale, m.min_el, m.hours)
        sky_key = base + (m.progress, m.above, tuple((s.norad, s.name, s.sunlit, s.az, s.el, s.range)
                                                     for s in m.sats if s.above or s.norad == m.hero),
                          tuple(p for p in m.passes if p.live))
        table_key = (m.state, m.no_location, m.passes, m.stale, m.stale_limit, m.error, m.error_ago, m.retry_in,
                     m.cut, m.min_el, m.hours, hours, ph)
        map_key = (self._home, m.state, m.utc, m.utc_text, m.hero, m.track, ph,
                   tuple((s.norad, s.name, s.lat, s.lon, s.alt, s.speed, s.sunlit) for s in m.sats))
        out = [("head", (0, 0, 1920, 112), head, draw_head),
               ("sky", SKY, sky_key, lambda c: sky_card(c, m)),
               ("table", (828, 124, 1060, ph), table_key, lambda c: passes_card(c, m, hours, ph)),
               ("map", (828, 124 + ph + 16, 1060, 916 - ph - 16), map_key,
                lambda c: map_card(c, m, 124 + ph + 16, 916 - ph - 16, self._home)),
               ("foot", (0, 1046, 1920, 34), (m.min_el,), lambda c: P.footer(c, footer_text(m)))]
        if not m.state and not m.no_location and (m.cur or m.nxt):
            out.insert(2, ("number", NUMBER, countdown(m), lambda c: number_part(c, m)))
        return out


# ---------------------------------------------------------------- the box
def box_picture(m: SM.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``satellites.sky`` box of ``w`` x ``h`` pixels. The design is 960 x 540: plot left, the pass
    and what follows it right; a tall box puts the text below, a small one leaves out the plot or the list."""
    w, h = max(1, w), max(1, h)
    scale = max(min(w / 960, h / 540), min(0.55, w / 560, h / 230))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    stale = m.stale is not None and not m.state
    P.card(c, 4, 4, rw - 8, rh - 8, level="unknown" if m.state else "warn" if stale else "ok")
    top = 58.0 if rh >= 200 else 8.0
    if top > 10:
        used = 24.0
        if stale:
            used += P.badge(c, rw - 24, 31, "warn", f"Elements {m.stale:.1f} d old", 13, anchor="r", solid=False) + 16
        elif not m.state and rw >= 620:
            note = f"{m.tracked} tracked" if m.no_location else f"{m.above} above the horizon  ·  {m.tracked} tracked"
            used += c.caps(rw - 24, 38, note, 13, wx.DIM, anchor="r", bold=False) + 16
        if rw - used - 24 > 180:
            c.caps(24, 38, "Satellites", 17, wx.SOFT)
    if m.state or m.no_location:
        _no_data(c, rw / 2, (top + rh) / 2 + 10, "unknown" if m.state else "info",
                 _sentence(m.state) if m.state else "Set the location secret", "" if m.state else
                 "for passes and the sky plot", rw - 40, 26)
        return c.done(w, h)
    hero = m.cur or m.nxt
    wide = rw >= rh * 1.3
    if wide:
        r = min((rh - top - 90) / 2, (rw * 0.5 - 100) / 2)
        cx, cy = r + 56, top + 36 + r
        x0, ty, bottom = cx + r + 72, top + 34, rh - 10
        tx = min(rw - 24, x0 + 560)             # a very wide box keeps the list readable
    else:
        r = min((rw - 110) / 2, (rh - top - 250) / 2)
        cx, cy = rw / 2, top + 36 + r
        x0, tx, ty, bottom = 24.0, rw - 24, cy + r + 66, rh - 10
    if r >= 70:
        sky(c, cx, cy, r, m, labels=False, k=max(0.5, min(1.2, r / 270)))
    else:                                           # no room for a plot: the text takes the whole box
        x0, ty = 24.0, top + 34
    room = tx - x0
    if hero is None:
        c.text(x0, ty + 40, P.fit(c, "No pass ahead", 30, room, True), 30, wx.TXT, bold=True)
        c.text(x0, ty + 76, P.fit(c, f"above {m.min_el}° in the next {m.hours} h", 20, room), 20, wx.LABEL)
        return c.done(w, h)
    y = ty
    if m.cur:
        c.circle(x0 + 7, y - 6, 6, fill=PATH)
        c.caps(x0 + 22, y, "Pass in progress", 15, PATH)
    else:
        c.caps(x0, y, "Next pass", 15, wx.LABEL)
    name, size = fit_size(c, hero.name, 36, room, True, 0.6)
    c.text(x0, y + 48, name, size, wx.TXT, bold=True)
    kind, value = countdown(m)
    ns = max(48.0, min(92.0, room / 4.2, bottom - y - 64))
    if y + 58 + ns * 0.75 <= bottom:
        base = y + 62 + ns * 0.78
        used = big_number(c, x0, base, kind, value, ns, anchor="l")
        if used + 110 <= room:
            c.caps(x0 + used + 16, base - 28, "until", 14, wx.LABEL)
            c.caps(x0 + used + 16, base - 6, "it sets" if m.cur else "it rises", 14, wx.LABEL)
        y = base
    else:
        y += 54
    tilde = "~" if stale else ""
    path = f"{compass(hero.rise_az)} → {compass(hero.set_az)}"
    s = m.sat(hero.norad)
    if m.cur:
        line = (f"el {s.el}°  ·  " if s and s.el is not None else "") + f"max {hero.max_el}°  ·  {path}"
    else:
        line = f"{tilde}{hero.rise}  ·  max {hero.max_el}°  ·  {path}"
    if y + 40 <= bottom:
        line, size = fit_size(c, line, 21, room)
        c.text(x0, y + 36, line, size, wx.SOFT)
        y += 36
    if hero.visible and y + 34 <= bottom:
        eye(c, x0 + 13, y + 30, 12)
        c.text(x0 + 34, y + 37, P.fit(c, "visible to the eye", 18, room - 34), 18, wx.SUN)
        y += 37
    rows = [p for p in m.passes if p.rise and not p.live and p is not hero][:3]
    fits = int((bottom - y - 60) // 42) + 1 if bottom - y >= 60 else 0
    if rows and fits > 0:
        c.line([(x0, y + 24), (tx, y + 24)], wx.CARD_EDGE, width=1.5, round_cap=False)
        c.caps(x0, y + 50, "then", 13, wx.DIM)
        for i, p in enumerate(rows[:fits]):
            yy = y + 86 + i * 42
            if yy > bottom:
                break
            vis = 34.0
            peak_x = tx - vis
            time_x = peak_x - 66
            c.text(x0, yy, P.fit(c, p.name, 22, time_x - c.tw(f"{tilde}{p.rise}", 22) - 12 - x0), 22, wx.TXT)
            c.text(time_x, yy, f"{tilde}{p.rise}", 22, wx.SOFT, anchor="rs")
            c.text(peak_x, yy, f"{p.max_el}°", 22, wx.TXT if p.max_el >= 45 else wx.SOFT, anchor="rs")
            if p.visible:
                eye(c, tx - 11, yy - 8, 11)
    return c.done(w, h)


# ---- the passes box ---------------------------------------------------------------------------------------------------

PASS_ROW, PASS_ROW_MAX, PASS_GAP = 76, 140, 8        # reference units: a card's least and most height, between two
PASS_TEXT_MIN = 130                                   # width of the text beside the arc; with less there is no arc


def _dome(c: wx.C, x: float, y: float, w: float, h: float, p: SM.BoxPass, card: tuple) -> None:
    """The pass seen from the side: it rises at the left foot, peaks at its elevation (the faint dome is the zenith),
    sets at the right foot. The feet carry the compass directions."""
    size = max(14.0, min(18.0, h * 0.22))
    foot = y + h - size - 6
    top = y + 6 + size
    rise = foot - top
    col = PATH if p.live else wx.SUN if p.visible else wx.SOFT

    def at(f: float, peak: float) -> tuple[float, float]:
        return x + w * f, foot - rise * peak * math.sin(math.pi * f)

    P.dashed(c, [at(i / 24, 1.0) for i in range(25)], wx.mix(wx.LABEL, card, 0.5), 1.2, 4, 5)
    c.line([(x - 4, foot), (x + w + 4, foot)], wx.LABEL, width=1.5, round_cap=False)
    el = max(0.0, min(90.0, p.max_el)) / 90
    c.line([at(i / 32, el) for i in range(33)], col, width=3.5)
    if p.live:
        c.circle(*at(p.done / 100, el), 6, fill=wx.TXT, outline=card, width=2)
    c.text(x + w / 2, foot - rise * el - 6, f"{p.max_el}°", size + 3, wx.TXT, anchor="ms", bold=True)
    c.text(x, foot + size + 3, compass(p.rise_az), size, wx.SOFT, anchor="ms")
    c.text(x + w, foot + size + 3, compass(p.set_az), size, wx.SOFT, anchor="ms")


def _countdown(c: wx.C, p: SM.BoxPass, h: float) -> tuple[str, str, float, float]:
    """(number, unit, size, width) of a card's countdown in a card ``h`` high."""
    big = max(30.0, min(56.0, h * 0.45))
    number = "<1" if p.mins < 1 else str(p.mins) if p.mins < 60 else f"{p.mins // 60}:{p.mins % 60:02d}"
    unit = "min" if p.mins < 60 else "h"
    return number, unit, big, c.tw(number, big, True) + 6 + c.tw(unit, big * 0.42)


def _pass_card(c: wx.C, x: float, y: float, w: float, h: float, p: SM.BoxPass, first: bool, tilde: str,
               room: float) -> None:
    """``room``: the width kept for the countdown, the same on every card so that the arcs line up."""
    card = wx.mix(PATH, wx.CARD, 0.82) if p.live else ROW_BAND if not first else wx.mix(PATH, wx.CARD, 0.94)
    c.rect(x, y, w, h, card, r=10, outline=PATH if p.live else None, width=2)
    # the countdown, at the right
    number, unit, big, _width = _countdown(c, p, h)
    right = x + w - 14
    uw = c.tw(unit, big * 0.42)
    mid = y + h / 2
    word = "NOW · sets in" if p.live else "rises in"
    c.text(right, mid - big * 0.42, word, 15, PATH if p.live else wx.LABEL, anchor="rs", bold=p.live)
    c.text(right, mid + big * 0.50, unit, big * 0.42, wx.LABEL, anchor="rs")
    c.text(right - uw - 6, mid + big * 0.50, number, big, wx.TXT, anchor="rs", bold=True)
    # the arc, left of the countdown; where the text would have no room beside it, the text names peak and direction
    tx = x + 14
    dw = max(100.0, min(w * 0.24, 300.0))
    dx = right - room - dw - 28         # the direction under the right foot stands out by half its width
    arc = dx - 20 - tx >= PASS_TEXT_MIN
    if arc:
        _dome(c, dx, y + 2, dw, h - 6, p, card)
    tw = (dx - 20 if arc else right - room - 10) - tx
    # name, time, duration at the left
    line = max(17.0, min(22.0, h * 0.21))
    full = max(19.0, min(28.0, h * 0.27))
    name, size = fit_size(c, p.name, full, tw, True, 0.7)
    three = h >= 100
    step = line * 1.35
    base = mid + (full * 0.75 - step * (2 if three else 1)) / 2        # baseline of the name: the block is centred
    c.text(tx, base, name, size, wx.TXT, bold=True)
    when = f"{tilde}{p.rise}"
    point = compass(p.rise_az)
    under = tw - (30 if p.visible else 0)                             # the last line leaves room for the eye
    lasts = [f"lasts {p.length} min"]
    if three:
        texts = [f"{when}  from {point}", f"{when}  {point}"]
        if arc:
            texts.append(when)                                        # the foot of the arc names the direction too
        sub, ss = shortest(c, texts, line + 2, tw)
        if not arc:
            lasts = [f"{p.max_el}°  ·  {p.length} min", f"{p.max_el}°"]
            if sub not in texts:                                      # no room beside the time: the line below has it
                sub, ss = shortest(c, [when], line + 2, tw)
                lasts = [f"{point}  {x}" for x in lasts] + [point]
        c.text(tx, base + step, sub, ss, wx.TXT)
    elif arc:
        lasts = [f"{when}  ·  {p.length} min", when]
    else:                                                             # direction first when it cannot follow the time
        lasts = [f"{when}  {p.max_el}° {point}", f"{when}  {point}", f"{point}  {when}"]
    y1 = base + step * (2 if three else 1)
    sub, ss = shortest(c, lasts, line, under)
    c.text(tx, y1, sub, ss, wx.SOFT)
    if p.visible:
        ex = tx + c.tw(sub, ss) + 20
        eye(c, ex, y1 - line * 0.35, 10)
        if three and ex + 18 + c.tw("visible", line) <= tx + tw:
            c.text(ex + 18, y1, "visible", line, wx.SUN)


def passes_picture(m: SM.PassesBox, w: int, h: int) -> Image.Image:
    """The picture of a ``satellites.passes`` box of ``w`` x ``h`` pixels: one card for every pass that fits."""
    w, h = max(1, w), max(1, h)
    scale = max(0.75, min(2.0, w / 620, h / 400))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    size = min(24.0, rw / 24)
    if m.state or m.no_location or not m.passes:
        if m.state:
            level, title, detail = "unknown", "Passes unknown", _sentence(m.state)
        elif m.no_location:
            level, title, detail = "info", "No passes without a location", "Set the location secret of the source."
        else:
            level, title = "info", "No visible passes ahead" if m.visible_only else "No passes ahead"
            detail = f"none with a peak of {m.min_el}° or more in the next {m.hours} h"
        _no_data(c, rw / 2, rh / 2, level, title, detail, rw - 16, min(size, rh / 6))
        return c.done(w, h)
    top = 4.0
    if m.stale is not None:
        P.sev_glyph(c, 18, 17, 20, "warn")
        c.text(36, 24, P.fit(c, f"Element sets are {m.stale:.1f} days old: times drift", 18, rw - 44, True), 18,
               wx.AMBER, bold=True)
        top = 36.0
    room = rh - top - 4
    n = max(1, min(len(m.passes), int((room + PASS_GAP) // (PASS_ROW + PASS_GAP))))
    each = min(PASS_ROW_MAX, (room - (n - 1) * PASS_GAP) / n)
    top += max(0.0, (room - n * each - (n - 1) * PASS_GAP) / 2)
    room = max(110.0, *(_countdown(c, p, each)[3] for p in m.passes[:n]),
               *(c.tw("NOW · sets in", 15, True) for p in m.passes[:n] if p.live))
    for i, p in enumerate(m.passes[:n]):
        _pass_card(c, 4, top + i * (each + PASS_GAP), rw - 8, each, p, i == 0, "~" if m.stale is not None else "", room)
    return c.done(w, h)
