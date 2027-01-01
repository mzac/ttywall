"""The ships page (#789, scene ``ships``) and the picture of the ``ais.chart`` box: a north-up chart with ship shapes by
heading and type, course vectors, trails and names; beside it the focus vessel, the vessels under way and the last
arrivals and departures. The values come from ``render/shipsmodel.py``, the ground from ``shipsmap.py``. Nothing moves
but the 1 Hz pulse of a distress device. **Not for navigation.** Pillow only; the only I/O is the map extract
(``osmmap``, in its own thread)."""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Callable, Hashable, Sequence

from PIL import Image

from ttywall.plugins import _ais as A
from ttywall.render import shipsmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import shipsmap
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.geo import Proj
from ttywall.render.gfx.osmmap import area_for

COLOURS = {"cargo": (110, 206, 124), "tanker": (240, 124, 160), "passenger": (96, 160, 255), "hsc": (240, 218, 92),
           "fishing": (226, 164, 122), "special": (72, 206, 190), "leisure": (184, 150, 255), "other": (156, 166, 182)}
NOT_FOR_NAVIGATION = "NOT FOR NAVIGATION"
CHART_X, CHART_Y, CHART_H = 33, 125, 842
Part = tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]
Rect = tuple[float, float, float, float]


def _arrow(c: wx.C, x: float, y: float, bearing: float, s: float, col: tuple, outline: bool = False) -> None:
    """The fixed mark of a vessel under way: an arrow head of length ``s`` centred on (x, y)."""
    pts = [wx.pol(x, y, s * 0.6, bearing), wx.pol(x, y, s * 0.55, bearing + 142), wx.pol(x, y, s * 0.2, bearing + 180),
           wx.pol(x, y, s * 0.55, bearing + 218)]
    if outline:
        c.line(pts + pts[:1], col, width=1.6, round_cap=False)
    else:
        c.poly(pts, col)


def _diamond(c: wx.C, x: float, y: float, r: float, col: tuple, filled: bool = True) -> None:
    pts = [(x, y - r), (x + r, y), (x, y + r), (x - r, y)]
    if filled:
        c.poly(pts, col)
    else:
        c.line(pts + pts[:1], col, width=1.6, round_cap=False)


class Mark:
    """Where and how one vessel is drawn on a chart."""

    def __init__(self, i: int, v: M.Vessel, x: float, y: float, ppk: float, ppm: float) -> None:
        self.i, self.v, self.x, self.y = i, v, x, y
        angle = v.heading if v.heading >= 0 else v.course if v.under_way else -1.0
        self.angle = angle
        self.hull = angle >= 0 and v.length * ppm >= 8 and not v.aton
        self.length = v.length * ppm if self.hull else (16.0 if v.under_way and angle >= 0 else 10.0)
        self.width = max(5.0, (v.beam or v.length * 0.18) * ppm) if self.hull else 11.0
        if self.hull and v.to_bow and v.length:      # the position is the antenna's: move to the middle of the hull
            fwd = (v.to_bow - v.length / 2) * ppm
            right = (v.beam / 2 - v.to_port) * ppm if v.to_port else 0.0
            self.x += fwd * math.sin(math.radians(angle)) + right * math.cos(math.radians(angle))
            self.y += -fwd * math.cos(math.radians(angle)) + right * math.sin(math.radians(angle))
        self.r = max(9.0, self.length / 2 + 3)
        if v.watch:
            self.r = max(18.0, self.r + 6)          # the ring the label stands beside
        if v.distress:
            self.r = 30.0                           # clear of the pulse

    def bow(self) -> tuple[float, float]:
        return (self.x, self.y) if self.angle < 0 else wx.pol(self.x, self.y, self.length / 2, self.angle)

    def vector_end(self, ppk: float, minutes: float) -> tuple[float, float] | None:
        v = self.v
        if not v.under_way or v.old_min or v.speed <= 0 or v.course < 0 or minutes <= 0:
            return None
        bx, by = self.bow()
        return wx.pol(bx, by, v.speed * 1.852 * minutes / 60 * ppk, v.course)

    def draw(self, c: wx.C) -> None:
        v, x, y = self.v, self.x, self.y
        col = COLOURS[v.group]
        if v.old_min:
            col = wx.mix(col, shipsmap.SEA, 0.2)
        if v.aton:
            _diamond(c, x, y, 5, wx.LABEL, False)
        elif self.hull:
            half, wide = self.length / 2, self.width / 2
            nose = min(self.width, self.length * 0.25)
            local = [(half, 0), (half - nose, wide), (-half + wide * 0.4, wide), (-half, wide * 0.7),
                     (-half, -wide * 0.7), (-half + wide * 0.4, -wide), (half - nose, -wide)]
            s, k = math.sin(math.radians(self.angle)), math.cos(math.radians(self.angle))
            pts = [(x + f * s + r * k, y - f * k + r * s) for f, r in local]
            if v.old_min:
                c.line(pts + pts[:1], col, width=1.6, round_cap=False)
            else:
                c.poly(pts, col)
            if v.status == A.AT_ANCHOR and not v.under_way:
                bx, by = wx.pol(x, y, half + 6, self.angle)
                _diamond(c, bx, by, 4, col, False)
        elif v.under_way and self.angle >= 0:
            _arrow(c, x, y, self.angle, 16, col, bool(v.old_min))
        elif v.status == A.AT_ANCHOR:
            _diamond(c, x, y, 6, col, not v.old_min)
        elif v.old_min:
            c.circle(x, y, 4.5, outline=col, width=1.6)
        else:
            c.circle(x, y, 4.5, fill=col)


def _text(c: wx.C, x: float, y: float, s: str, size: float, col: tuple, bold: bool = False) -> None:
    c.d.text(c.pt(x, y), s, font=c.F(size, bold), fill=col, anchor="ls", stroke_width=max(1, c.p(3)),
             stroke_fill=shipsmap.SEA)


def _labelled(v: M.Vessel, focus: bool, labels: str, box: bool, range_nm: float) -> bool:
    if labels == "off":
        return False
    important = bool(v.distress or v.watch or focus)
    if labels == "watch":
        return bool(v.distress or v.watch)
    if v.aton:
        return range_nm <= 0.5
    if important:
        return True
    if v.under_way:
        return True
    if labels == "moving":
        return False
    if box:
        return v.length >= 60
    return v.length >= 25 or range_nm <= 2          # small craft at rest only when zoomed in


def place_labels(c: wx.C, marks: Sequence[Mark], taken: list[Rect], rect: Rect, focus: int | None, o: dict, *,
                 box: bool, range_nm: float, spots: dict) -> list[tuple[Mark, Rect, tuple[str, ...]]]:
    """Greedy placement, the important first, vessels at rest last; a label keeps its place while it is free. A label
    that finds no room with two lines tries the name alone, then it is left out."""
    x0, y0, x1, y1 = rect
    order = sorted(marks, key=lambda m: (not m.v.distress, not m.v.watch, m.i != focus, not m.v.under_way,
                                         m.v.km, m.i))
    out: list[tuple[Mark, Rect, tuple[str, ...]]] = []
    for m in order:
        v = m.v
        if len(out) >= o.get("max_labels", 25) or not _labelled(v, m.i == focus, o.get("labels", "all"), box, range_nm):
            continue
        moving = v.under_way or bool(v.distress or v.watch)
        name = v.label if len(v.label) <= 24 else v.label[:23] + "…"
        second = ""
        if v.distress:
            name, second = "DISTRESS" if not v.mmsi else M.DEVICES.get(v.mmsi[:3], "DISTRESS"), "distress device"
        elif v.under_way and v.speed >= 0 and not box:
            second = f"{v.speed:.1f} kn" if o.get("unit") != "km" else f"{v.speed * 1.852:.0f} km/h"
            if v.old_min:
                second += f"  ·  {v.old_min} min old"
        size = 15 if moving else 13
        r = m.r
        key = (v.label, v.mmsi)
        tries_of = [((name, second) if second else (name,), taken), ((name,), taken)]
        if v.distress or v.watch or m.i == focus:  # these are named even over a place name or a course vector
            tries_of.append(((name,), [t for _, t, _ in out]))
        for lines, busy in tries_of:
            w = max(c.tw(lines[0], size, moving), c.tw(lines[1], 13) if len(lines) > 1 else 0)
            h = size + 4 + (16 if len(lines) > 1 else 0)
            g = 4
            spots_for = [(m.x + r + g, m.y - h + 6), (m.x + r + g, m.y - h / 2), (m.x + r + g, m.y - 6),
                         (m.x - r - g - w, m.y - h + 6), (m.x - r - g - w, m.y - h / 2), (m.x - r - g - w, m.y - 6),
                         (m.x - w / 2, m.y - r - g - h), (m.x - w / 2, m.y + r + g), (m.x + r + 20, m.y - h / 2),
                         (m.x - r - 20 - w, m.y - h / 2), (m.x - w / 2, m.y - r - 20 - h), (m.x - w / 2, m.y + r + 20)]
            old = spots.get(key)
            tries = ([old] if old is not None else []) + [n for n in range(len(spots_for)) if n != old]
            found = None
            for n in tries:
                lx, ly = spots_for[n]
                b = (lx - 2, ly, lx + w + 2, ly + h)
                if b[0] >= x0 and b[2] <= x1 and b[1] >= y0 and b[3] <= y1 and not shipsmap._hit(b, busy):
                    found = (n, b)
                    break
            if found:
                spots[key] = found[0]
                taken.append(found[1])
                out.append((m, found[1], lines))
                break
    return out


class Chart:
    """One chart picture on a canvas of a given resolution, with its ground and its ships cached apart."""

    def __init__(self) -> None:
        self._base: tuple[Any, Image.Image, list[Rect]] | None = None
        self._ships: tuple[Any, Image.Image] | None = None
        self.spots: dict = {}
        self.labels: list[Rect] = []                 # the boxes of the last picture's labels
        self.bases = 0

    def image(self, m: M.Model, o: dict, rect: Rect, k: float, area: Any, home: Any, *, box: bool = False) -> Image.Image:
        """The chart of ``rect`` (x, y, w, h) at ``k`` pixels per reference unit."""
        x, y, w, h = rect
        range_km = m.range * m.unit_km
        version = None if area is None or area.store is None else (area.key(), area.store.built)
        plate = "" if box else (f"{o['title']}  ·  north up" if o.get("title") else "North up")
        bkey = (rect, k, m.range, m.unit, m.offset, o["map"], version, None if area is None else area.state, home,
                o.get("rings", True), o.get("show_observer", False), plate)
        if self._base is None or self._base[0] != bkey:
            c = wx.C(k / wx.SS, origin=(x, y), size=(w, h), bg=shipsmap.SEA)
            taken = shipsmap.draw_base(c, rect=rect, range_km=range_km, range_value=m.range, unit=m.unit,
                                       offset=m.offset, mode=o["map"], area=area, home=home,
                                       rings=o.get("rings", True), observer=o.get("show_observer", False), plate=plate,
                                       ring_labels=not box)
            self._base = (bkey, c.img, taken)
            self._ships = None
            self.bases += 1
        vessels = tuple((v.label, v.x, v.y, v.placed, v.speed, v.course, v.heading, v.length, v.beam, v.to_bow,
                         v.to_port, v.status, v.old_min, v.under_way, v.watch, v.distress, v.group, v.mmsi, v.trail)
                        for v in m.vessels)
        skey = (vessels, m.focus.index if m.focus else None, m.live, m.reason, m.vector_min)
        if self._ships is None or self._ships[0] != skey:
            c = wx.C(k / wx.SS, origin=(x, y), size=(w, h))
            c.img.paste(self._base[1])
            self.labels = self._draw_ships(c, m, o, rect, list(self._base[2]), box)
            self._ships = (skey, c.img)
        return self._ships[1]

    def marks(self, m: M.Model, rect: Rect) -> list[Mark]:
        x, y, w, h = rect
        ppk = h / 2 / (m.range * m.unit_km)
        out = []
        for i, v in enumerate(m.vessels):
            if not v.placed or v.base:
                continue
            px = x + w / 2 + (v.x - m.offset[0]) * ppk
            py = y + h / 2 - (v.y - m.offset[1]) * ppk
            if x - 40 <= px <= x + w + 40 and y - 40 <= py <= y + h + 40:
                out.append(Mark(i, v, px, py, ppk, ppk / 1000.0))
        return out

    def _draw_ships(self, c: wx.C, m: M.Model, o: dict, rect: Rect, taken: list[Rect], box: bool) -> list[Rect]:
        x, y, w, h = rect
        if not m.live:
            self._panel(c, m, rect)
            return []
        ppk = h / 2 / (m.range * m.unit_km)
        marks = self.marks(m, rect)
        marks.sort(key=lambda k: (bool(k.v.distress), k.v.under_way, -k.i))     # moored first, distress on top
        focus = m.focus.index if m.focus else None
        # the white ring: the closest vessel under way, also while the card shows a watched one
        near = min((k for k in marks if k.v.under_way and not k.v.distress), key=lambda k: (k.v.km, k.i), default=None)
        ringed = near.i if near is not None else focus
        for k in marks:                                                         # trails and vectors under the hulls
            v = k.v
            col = COLOURS[v.group]
            if v.under_way:
                n = len(v.trail)
                for j, (e, nn) in enumerate(v.trail[:-1]):
                    c.circle(x + w / 2 + (e - m.offset[0]) * ppk, y + h / 2 - (nn - m.offset[1]) * ppk, 2.3,
                             fill=wx.mix(col, shipsmap.SEA, 0.82 - 0.57 * (j + 1) / n))
            end = k.vector_end(ppk, m.vector_min)
            if end is not None:
                bx, by = k.bow()
                line = wx.mix(col, shipsmap.SEA, 0.2)
                c.line([(bx, by), end], line, width=1.4, round_cap=False)
                c.line([wx.pol(*end, 5, v.course + 90), wx.pol(*end, 5, v.course - 90)], line, width=1.4,
                       round_cap=False)
        for k in marks:
            if k.v.distress:
                c.circle(k.x, k.y, 12, fill=shipsmap.SEA, outline=P.level_colour(k.v.distress), width=3)
                for a, b in ((-1, -1), (-1, 1)):
                    c.line([(k.x + a * 5, k.y + b * 5), (k.x - a * 5, k.y - b * 5)], P.level_colour(k.v.distress),
                           width=2.5)
            else:
                k.draw(c)
            if k.v.watch:
                c.circle(k.x, k.y, k.r, outline=P.CYAN, width=2.5)
            elif k.i == ringed and not k.v.distress:
                c.circle(k.x, k.y, max(14.0, k.r + 3), outline=wx.TXT, width=1.6)
            r = max(6.0, k.r - 2) if not (k.v.watch or k.v.distress) else k.r
            taken.append((k.x - r, k.y - r, k.x + r, k.y + r))
            end = k.vector_end(ppk, m.vector_min)
            if end is not None:
                bx, by = k.bow()
                for f in (0.35, 0.65, 0.95):
                    px, py = bx + (end[0] - bx) * f, by + (end[1] - by) * f
                    taken.append((px - 3, py - 3, px + 3, py + 3))
        placed = place_labels(c, marks, taken, (x + 4, y + 4, x + w - 4, y + h - 4), ringed,
                              {**o, "unit": m.unit}, box=box, range_nm=m.range * m.unit_km / 1.852, spots=self.spots)
        for k, b, lines in placed:
            v = k.v
            moving = v.under_way or bool(v.distress or v.watch)
            col = P.level_colour(v.distress) if v.distress else wx.TXT if moving else wx.SOFT
            size = 15 if moving else 13
            _text(c, b[0] + 2, b[1] + size, lines[0], size, col, moving)
            if len(lines) > 1:
                _text(c, b[0] + 2, b[1] + size + 16, lines[1], 13,
                      wx.mix(col, shipsmap.SEA, 0.25) if v.distress else wx.LABEL)
        if len(self.spots) > 2000:
            self.spots.clear()
        return [b for _, b, _ in placed]

    def _panel(self, c: wx.C, m: M.Model, rect: Rect) -> None:
        x, y, w, h = rect
        pw, ph = min(720.0, w - 40), 148.0
        px, py = x + (w - pw) / 2, y + (h - ph) / 2 - 20
        c.rect(px, py, pw, ph, wx.CARD, r=14, outline=wx.UNKNOWN, width=2)
        P.sev_glyph(c, px + 55, py + 62, 50, "unknown")
        c.text(px + 104, py + 60, "No ships to show", 34, wx.TXT, bold=True)
        c.text(px + 104, py + 96, P.fit(c, m.reason, 18, pw - 124), 18, wx.SOFT)
        c.text(px + 104, py + 122, P.fit(c, m.detail, 18, pw - 124), 18, wx.LABEL)


# ---------------------------------------------------------------- the side panel
def _chip(c: wx.C, x: float, y: float, v: M.Vessel, s: float = 18) -> None:
    col = COLOURS[v.group]
    if v.under_way and v.course >= 0:
        _arrow(c, x, y, v.course, s, col)
    elif v.status == A.AT_ANCHOR:
        _diamond(c, x, y, s * 0.32, col)
    else:
        c.circle(x, y, s * 0.27, fill=col)


def _speed(v: M.Vessel, m: M.Model) -> str:
    return A.fmt_speed(v.speed, m.unit == "km")


def _dist(v: M.Vessel, m: M.Model) -> str:
    return A.fmt_dist(v.km if v.placed else None, m.unit == "km").replace("-", "–")


def focus_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    f = m.focus
    if f is None:
        P.card(c, x, y, w, h, "closest vessel")
        c.text(x + 22, y + 90, "No vessels heard", 30, wx.SOFT)
        return
    v = m.vessels[f.index]
    right = x + w - 22
    age = f"heard {f.age_s} s ago" if f.age_s < 120 else f"heard {f.age_s // 60} min ago"
    P.card(c, x, y, w, h, None, f"eta {v.eta}" if f.watched and v.eta else age)
    if f.watched:
        c.circle(x + 28, y + 27, 6, fill=P.CYAN)
        c.caps(x + 42, y + 32, f.word, 15, P.CYAN)
    else:
        c.caps(x + 22, y + 32, f.word, 15)
    c.text(x + 22, y + 78, P.fit(c, v.label, 36, w - 44, True), 36, wx.TXT, bold=True)
    _chip(c, x + 31, y + 104, replace(v, under_way=True, course=90.0), 20)
    line = [M.KIND_WORDS.get(v.code, "Vessel")]
    if v.mmsi:
        line.append(f"MMSI {v.mmsi}")
    if v.callsign and f.watched:
        line.append(v.callsign)
    c.text(x + 48, y + 110, P.fit(c, "  ·  ".join(line), 18, w - 70), 18, wx.LABEL)
    low = y + h - 316                          # the card is 316 high; a lower one moves its bottom part up
    c.value(x + 22, y + 206, _dist(v, m), m.unit, 88, wx.TXT, wx.LABEL, usize=30, gap=10)
    if v.placed:
        c.text(x + 244, y + 166, f"{M.compass(v.bearing)}  {v.bearing:03.0f}°", 26, wx.SOFT)
        c.caps(x + 244, y + 198, "from you", 13, wx.DIM)
    speed_unit = "km/h" if m.unit == "km" else "kn"
    speed = _speed(v, m).replace("-", "–")
    c.value(right, y + 172, speed, speed_unit, 44, wx.TXT, wx.LABEL, usize=19, anchor="r")
    if v.under_way and v.course >= 0:
        course = f"course {M.compass(v.course)} {v.course:03.0f}°"
    else:
        course = A.STATUS_WORDS[v.status] if 0 <= v.status < len(A.STATUS_WORDS) else "at rest"
    c.text(right, y + 204, course, 17, wx.LABEL, anchor="rs")
    base = y + 231 + min(0, low)
    c.line([(x + 22, base), (right, base)], wx.CARD_EDGE, width=1, round_cap=False)
    if v.length:
        length, beam = min(306.0, max(12.0, v.length * 1.02)), max(7.0, min(34.0, (v.beam or v.length * 0.18) * 1.0))
        mid = base + 27
        c.line([(x + 22, mid + 11), (x + 328, mid + 11)], wx.GRID, width=1, round_cap=False)
        nose = min(length * 0.25, beam * 1.6)
        c.poly([(x + 22, mid - beam / 2 + 2), (x + 26, mid - beam / 2), (x + 22 + length - nose, mid - beam / 2),
                (x + 22 + length, mid), (x + 22 + length - nose, mid + beam / 2), (x + 26, mid + beam / 2),
                (x + 22, mid + beam / 2 - 2)], COLOURS[v.group])
        c.text(right, base + 24, f"{v.length} × {v.beam or '–'} m", 19, wx.SOFT, anchor="rs")
        c.text(right, base + 45, f"draught {v.draught:g} m" if v.draught else "draught not sent", 14, wx.DIM,
               anchor="rs")
    else:
        c.text(x + 22, base + 30, "size not sent", 15, wx.DIM)
    if h >= 316 and (v.destination or (v.eta and not f.watched)):
        used = c.caps(x + 22, base + 72, "to", 13, wx.DIM)
        text = v.destination or "–"
        if v.eta and not f.watched:
            text += f"  ·  ETA {v.eta}"
        c.text(x + 34 + used, base + 74, P.fit(c, text, 18, w - 66 - used), 18, wx.SOFT)


def _rows(h: float) -> int:
    return max(1, int((h - 70) // 36))


def list_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    right = x + w - 22
    P.card(c, x, y, w, h, "under way", "nearest first")
    c.caps(right - 64, y + 55, "km/h" if m.unit == "km" else "kn", 13, wx.DIM, anchor="r", bold=False)
    c.caps(right, y + 55, m.unit, 13, wx.DIM, anchor="r", bold=False)
    room = _rows(h)
    under = list(m.under)
    shown = under[:room]
    yy = y + 80

    def row(i: int, yy: float, rest: bool) -> None:
        v = m.vessels[i]
        col = P.CYAN if v.watch else wx.SOFT if rest else wx.TXT
        _chip(c, x + 32, yy - 6, v)
        c.text(x + 52, yy, P.fit(c, v.label, 19, 244, v.watch), 19, col, bold=v.watch)
        c.mono(x + 314, yy, v.code if v.code != "-" else "–", 14, wx.DIM)
        if rest:
            word = A.STATUS_WORDS[v.status] if v.status in (A.AT_ANCHOR, A.MOORED, A.AGROUND) else "at rest"
            c.text(right - 64, yy, word, 15, wx.LABEL, anchor="rs")
        else:
            c.text(x + 404, yy, M.compass(v.course).replace("-", "–"), 15, wx.LABEL, anchor="rs")
            c.text(right - 64, yy, _speed(v, m).replace("-", "–"), 19, wx.SOFT, anchor="rs")
        c.text(right, yy, _dist(v, m), 19, col, anchor="rs")

    for n, i in enumerate(shown):
        row(i, yy, False)
        if n < len(shown) - 1:
            c.line([(x + 22, yy + 12), (right, yy + 12)], wx.CARD_EDGE, width=1, round_cap=False)
        yy += 36
    if not under:
        c.text(x + 22, yy, "Nothing under way", 19, wx.LABEL)
        yy += 36
    if len(under) > len(shown):
        c.text(x + 52, yy - 4, f"+{len(under) - len(shown)} more", 15, wx.DIM)
        return
    left = int((y + h - 24 - (yy + 30)) // 36)
    if m.rest and left >= 1:
        c.line([(x + 22, yy - 16), (right, yy - 16)], wx.GRID, width=1, round_cap=False)
        c.caps(x + 22, yy + 8, "at rest", 13, wx.LABEL)
        yy += 40
        for i in m.rest[:left]:
            row(i, yy, True)
            yy += 36
        if len(m.rest) > left:
            c.text(x + 52, min(yy - 6, y + h - 10), f"+{len(m.rest) - left} more at rest", 15, wx.DIM)


def moves_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    right = x + w - 22
    P.card(c, x, y, w, h, "arrivals and departures", "newest first")
    room = max(1, int((h - 58) // 36))
    yy = y + 78
    if not m.movements:
        c.text(x + 22, yy, "None seen yet", 19, wx.LABEL)
    for n, (when, kind, label, place) in enumerate(m.movements[:room]):
        c.mono(x + 22, yy, when, 16, wx.SOFT)
        arrive = kind == "ARR"
        col = (72, 206, 190) if arrive else wx.LABEL
        bx = x + 118
        c.rect(bx, yy - 18, 62, 23, wx.mix(col, wx.CARD, 0.78), r=5, outline=wx.mix(col, wx.CARD, 0.4), width=1)
        ax = bx + 12
        c.poly([(ax - 4, yy - 10), (ax + 4, yy - 10), (ax, yy - 3)] if arrive
               else [(ax - 4, yy - 3), (ax + 4, yy - 3), (ax, yy - 10)], col)
        c.text(bx + 20, yy - 2, kind, 13, col, bold=True)
        used = c.tw(P.fit(c, place, 15, 150), 15)
        c.text(x + 192, yy, P.fit(c, label, 19, w - 226 - used), 19, wx.TXT)
        c.text(right, yy, P.fit(c, place, 15, 150), 15, wx.LABEL, anchor="rs")
        if n < min(room, len(m.movements)) - 1:
            c.line([(x + 22, yy + 12), (right, yy + 12)], wx.CARD_EDGE, width=1, round_cap=False)
        yy += 36


def distress_card(c: wx.C, m: M.Model, x: float, y: float, w: float, h: float) -> None:
    d = m.distress[0]
    v = m.vessels[d.index]
    col = P.level_colour(d.level)
    c.rect(x, y, w, h, wx.CARD, r=14, outline=wx.mix(col, wx.CARD, 0.4), width=2)
    P.sev_glyph(c, x + 36, y + 29, 26, d.level if d.level != "ok" else "info")
    c.caps(x + 58, y + 35, "distress device heard", 15, col)
    if len(m.distress) > 1:
        c.caps(x + w - 20, y + 35, f"+{len(m.distress) - 1} more", 13, wx.DIM, anchor="r", bold=False)
    name = f"{d.device}  ·  MMSI {d.mmsi}" if d.mmsi else f"{d.device}  ·  {v.label}"
    c.text(x + 22, y + 81, P.fit(c, name, 26, w - 44, True), 26, wx.TXT, bold=True)
    line = [f"{_dist(v, m)} {m.unit}  {M.compass(v.bearing)} {v.bearing:03.0f}°"] if v.placed else []
    if d.heard:
        line.append(f"first heard {d.heard}")
    if d.text:
        line.append(f"text “{d.text}”")
    c.text(x + 22, y + 114, P.fit(c, "  ·  ".join(line), 17, w - 44), 17, wx.SOFT)
    c.text(x + 22, y + 146, "Often a test on board. This display alerts no one:", 15, wx.LABEL)
    c.text(x + 22, y + 168, "in an emergency call the coastguard.", 15, wx.LABEL)


def legend(c: wx.C, m: M.Model, o: dict, x: float, y: float, w: float) -> None:
    xx = x + 32
    for group, word in M.GROUPS:
        _arrow(c, xx, y - 5, 90, 17, COLOURS[group])
        c.text(xx + 14, y, word, 15, wx.SOFT)
        xx += c.tw(word, 15) + 40
    y += 29
    c.rect(x + 24, y - 9, 34, 8, wx.LABEL, r=3)
    items: list[tuple[str, Callable[[float], None]]] = [
        ("under way", lambda px: _arrow(c, px, y - 5, 90, 17, wx.LABEL)),
        ("moored", lambda px: c.circle(px, y - 5, 4.5, fill=wx.LABEL)),
        ("at anchor", lambda px: _diamond(c, px, y - 5, 6, wx.LABEL))]
    c.text(x + 68, y, "hull to scale", 14, wx.LABEL)
    xx = x + 68 + c.tw("hull to scale", 14) + 30
    for word, mark in items:
        mark(xx)
        c.text(xx + 14, y, word, 14, wx.LABEL)
        xx += c.tw(word, 14) + 44
    if m.vector_min:
        c.line([(xx - 6, y - 5), (xx + 26, y - 5), (xx + 26, y - 10), (xx + 26, y)], wx.LABEL, width=1.4,
               round_cap=False)
        word = f"where it is in {m.vector_min:g} min"
        c.text(xx + 36, y, word, 14, wx.LABEL)
        xx += c.tw(word, 14) + 66
    if m.trail_min:
        for n in range(5):
            c.circle(xx + n * 7, y - 5, 2.3, fill=wx.mix(wx.LABEL, wx.CARD, 0.1 + n * 0.15))
        word = f"last {m.trail_min} min"
        c.text(xx + 40, y, word, 14, wx.LABEL)
        xx += c.tw(word, 14) + 68
    _arrow(c, xx, y - 5, 90, 17, wx.LABEL, outline=True)
    c.text(xx + 14, y, "position over 3 min old", 14, wx.LABEL)


def footer_text(o: dict, feed: str = "", credit: str = "") -> str:
    """``feed``: the online service the vessels come from, with its required ``credit`` line."""
    where = ([credit or feed, "positions a minute old or more"] if feed else
             ["positions as received by your own receiver (AIS-catcher), up to minutes late"])
    parts = [NOT_FOR_NAVIGATION, *where,
             "ships without AIS are not shown"]
    if o["map"] == "detailed":
        parts.append("map © OpenStreetMap contributors")
    elif o["map"] == "coarse":
        parts.append("map: Natural Earth")
    return "  ·  ".join(parts)


class ShipsScene(P.PartsScene):
    """The full-screen ships page."""

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", alerts: bool = True, tc: Sequence = (),
                 osm_cache: str | None = None, **options: Any) -> None:
        super().__init__(w, h, fmt=fmt, alerts=alerts, tc=tc)
        self.options = {"map": "detailed", "range": 1.0, "panel": "right", "legend": True, **options}
        self.osm_cache = osm_cache
        self.wants_home = self.options["map"] != "none"
        self.home: tuple[float, float] | None = None
        self.area: Any = None
        self.chart = Chart()
        self._auto: float | None = None
        self._want: tuple[float, float] | None = None

    def set_home(self, home: tuple[float, float] | None) -> None:
        if home != self.home:
            self.home = home
            self._model_key = None

    def credit(self, view: Any) -> None:
        return None                                  # the page words its own footer

    def _range(self, view: Any, t: float) -> float:
        """``auto``: the smallest range for 90 % of the vessels, changed only after wanting to for 2 minutes."""
        if view is None or "tracks" not in view.facts:
            return self._auto or 1.0
        want = M.wanted_range(view, self.options)
        if self._auto is None or want == self._auto:
            self._auto, self._want = want, None
        elif self._want is None or self._want[0] != want:
            self._want = (want, t)
        elif t - self._want[1] >= 120:
            self._auto, self._want = want, None
        return self._auto

    def _area(self, m: M.Model, aspect: float) -> Any:
        o = self.options
        if o["map"] != "detailed" or self.home is None:
            return None
        return area_for(Proj(*self.home).inv(*m.offset), url=o.get("overpass_url") or None, detail="normal",
                        file=o.get("map_file") or None, cache_dir=self.osm_cache,
                        refresh_days=o.get("map_refresh_days", 30),
                        marine=shipsmap.reach_for(m.range * m.unit_km, aspect))

    def layout(self) -> tuple[int, bool]:
        """(cards of the side panel: 3, 2 or 0; the legend)."""
        o = self.options
        cards = 0 if o["panel"] == "off" or self.size[0] < 800 else 2 if self.size[0] < 1024 else 3
        return cards, bool(o["legend"])

    def chart_rect(self) -> tuple[int, int, int, int]:
        cards, leg = self.layout()
        return CHART_X, CHART_Y, 1298 if cards else 1854, CHART_H if leg else CHART_H + 72

    def model(self, view: Any, t: float) -> tuple[M.Model, Any]:
        rng = self._range(view, t) if self.options["range"] == "auto" else None
        m = M.build(view, t, self.options, rng)
        if view is not None:
            m = _with_eta(m, t, self.options)
        x, y, w, h = self.chart_rect()
        self.area = self._area(m, w / h)
        version = None if self.area is None else (self.area.state, None if self.area.store is None
                                                  else self.area.store.built)
        return m, (version, self.home)

    def parts(self, model: Any) -> list[Part]:
        m, ground = model
        o = self.options
        cards, leg = self.layout()
        x, y, w, h = self.chart_rect()
        clock = (m.clock, m.weekday, m.date)
        out: list[Part] = [("header", (0, 0, 1920, 116), (clock, m.live, m.info, m.strip, m.pills),
                            lambda c: self._header(c, m))]

        def frame(c: wx.C) -> None:
            P.card(c, 32, 124, w + 2, 916)
            if leg:
                legend(c, m, o, 32, 995, w)

        out.append(("frame", (32, 124, w + 2, 917), (leg, m.vector_min, m.trail_min), frame))

        def chart(c: wx.C) -> None:
            img = self.chart.image(m, o, (x, y, w, h), c.K, self.area, self.home)
            c.img.paste(img, c.pt(x, y))

        chart.overlap = True  # type: ignore[attr-defined]
        vessels = tuple(replace(v, eta="", destination="", draught=0.0) for v in m.vessels)
        skey = (vessels, m.focus.index if m.focus else None, m.range, m.unit, m.offset, m.vector_min, m.live,
                m.reason, ground)
        out.append(("chart", (x, y, w, h), skey, chart))
        for n, d in enumerate(m.distress[:3]):
            out += self._pulse(m, n, d, (x, y, w, h), chart)
        if cards:
            out += self._side(m, cards)
        out.append(("footer", (0, 1040, 1920, 40), (o["map"], m.feed, m.credit),
                    lambda c: P.footer(c, footer_text(o, m.feed, m.credit))))
        return out

    def _pulse(self, m: M.Model, n: int, d: M.Distress, rect: tuple, chart: Callable) -> list[Part]:
        x, y, w, h = rect
        v = m.vessels[d.index]
        if not v.placed:
            return []
        ppk = h / 2 / (m.range * m.unit_km)
        px = x + w / 2 + (v.x - m.offset[0]) * ppk
        py = y + h / 2 - (v.y - m.offset[1]) * ppk
        if not (x + 32 <= px <= x + w - 32 and y + 32 <= py <= y + h - 32):
            return []
        box = (int(px) - 32, int(py) - 32, 64, 64)
        col = P.level_colour(d.level)
        phase = m.phase

        def draw(c: wx.C) -> None:
            chart(c)
            c.circle(px, py, 20, outline=wx.mix(col, shipsmap.SEA, 0.25 if phase else 0.55), width=2.5)
            c.circle(px, py, 29, outline=wx.mix(col, shipsmap.SEA, 0.8 if phase else 0.35), width=2)

        draw.overlap = True  # type: ignore[attr-defined]
        return [(f"pulse.{n}", box, (phase, px, py, col, v, m.range), draw)]

    def _side(self, m: M.Model, cards: int) -> list[Part]:
        x, w = 1348, 540

        def part(name: str, y: int, h: int, key: Hashable, draw: Callable) -> Part:
            return name, (x, y, w, h), key, lambda c: draw(c, m, x, y, w, h)

        if not m.live:
            def empty(c: wx.C) -> None:
                P.card(c, x, 124, w, 916, "closest  ·  under way  ·  arrivals", level="unknown")
                c.text(x + 22, 214, "–", 40, wx.DIM)
                c.text(x + 22, 260, "no data", 19, wx.LABEL)

            return [("side.empty", (x, 124, w, 916), m.reason, empty)]
        out: list[Part] = []
        focus = None if m.focus is None else (m.focus, m.vessels[m.focus.index], m.unit, m.hour_format)
        rows = tuple((m.vessels[i].label, m.vessels[i].code, m.vessels[i].group, m.vessels[i].course,
                      m.vessels[i].speed, _dist(m.vessels[i], m), m.vessels[i].watch, m.vessels[i].status, i in m.under)
                     for i in m.under[:20] + m.rest[:20])
        lkey = (rows, len(m.under), len(m.rest), m.unit)
        if cards == 2:
            out.append(part("focus", 124, 316, focus, focus_card))
            out.append(part("list", 456, 584, lkey, list_card))
        elif m.distress:
            d = m.distress[0]
            out.append(part("distress", 124, 190, (m.distress, m.vessels[d.index], m.unit), distress_card))
            out.append(part("focus", 330, 300, focus, focus_card))
            out.append(part("list", 646, 234, lkey, list_card))
            out.append(part("moves", 896, 144, m.movements, moves_card))
        else:
            out.append(part("focus", 124, 316, focus, focus_card))
            out.append(part("list", 456, 316, lkey, list_card))
            out.append(part("moves", 788, 252, m.movements, moves_card))
        return out

    def _header(self, c: wx.C, m: M.Model) -> None:
        P.header(c, "Ships", m.clock, m.weekday, m.date, live=m.live, live_word="Live" if m.live else "No data",
                 info=m.info, strip=m.strip or ("VESSELS –   UNDER WAY –   RECEIVER  no answer" if not m.live else ""),
                 alarms=m.pills)


def _with_eta(m: M.Model, t: float, o: dict) -> M.Model:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(o.get("tz") or "UTC")
    if not any(v.eta for v in m.vessels):
        return m
    return replace(m, vessels=tuple(replace(v, eta=M.eta_text(v.eta, t, tz, m.hour_format)) if v.eta else v
                                    for v in m.vessels))


# ---------------------------------------------------------------- the box
def box_picture(m: M.Model, o: dict, area: Any, home: Any, w: int, h: int, chart: Chart | None = None) -> Image.Image:
    """The picture of an ``ais.chart`` box: the chart, names of moving and large vessels, one line for the closest.
    Designed at 960 x 540 and scaled into the box. ``chart`` keeps the ground and the label places between pictures."""
    w, h = max(1, w), max(1, h)
    s = min(w / 960, h / 540)
    pw, ph = max(1, round(960 * s)), max(1, round(540 * s))
    c = P.canvas(pw, ph, s)
    P.card(c, 4, 4, 952, 532, level="ok" if m.live else "unknown")
    title = f"Ships  ·  {o['title']}" if o.get("title") else "Ships"
    c.caps(24, 38, title, 17, wx.SOFT)
    if m.live:
        c.caps(936, 38, f"{len(m.under) + len(m.rest)} vessels  ·  {len(m.under)} under way", 13, wx.DIM, anchor="r",
               bold=False)
    rect = (15, 56, 930, 422)
    c.img.paste((chart or Chart()).image(m, {**o, "title": ""}, rect, c.K, area, home, box=True), c.pt(rect[0], rect[1]))
    if m.focus is not None:
        v = m.vessels[m.focus.index]
        _chip(c, 36, 505, v, 20)
        used = c.text(56, 512, P.fit(c, v.label, 20, 300, True), 20, wx.TXT, bold=True)
        bits = [m.focus.word]
        if v.placed:
            bits.append(f"{_dist(v, m)} {m.unit} {M.compass(v.bearing)}")
        if v.speed >= 0:
            bits.append(f"{_speed(v, m)} {'km/h' if m.unit == 'km' else 'kn'}")
        c.text(70 + used, 512, P.fit(c, "  ·  ".join(bits), 17, 680 - used), 17, wx.SOFT)
    c.caps(936, 503, NOT_FOR_NAVIGATION, 13, wx.LABEL, anchor="r", bold=False)
    credit = {"detailed": "map © OpenStreetMap contributors", "coarse": "map: Natural Earth"}.get(o["map"], "")
    if credit:
        c.text(936, 524, credit, 13, wx.DIM, anchor="rs")
    out = Image.new("RGB", (w, h), wx.BG)
    out.paste(c.done(pw, ph), ((w - pw) // 2, (h - ph) // 2))
    return out
