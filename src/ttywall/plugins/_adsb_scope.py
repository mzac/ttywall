"""The ``adsb.radar`` widget: a radar scope drawn as vector graphics (``PixelCanvas``) into cells.

North up, the receiver in the centre, range rings with distance labels, compass letters and bearing ticks, every
aircraft as a target plus a heading leader line, a two-line data block next to it (callsign; altitude, climb mark,
speed) with sticky, collision-avoiding placement, short trails, and optionally the flight list on the right.

Where the profile has half blocks (``linux-blocks``, ``xterm``) a cell is two square pixels and everything is a
line or circle of pixels; on the stock console font a pixel is a cell (rings become dotted ellipses) and a leader is
one line glyph in the cell the aircraft is heading for. Colours are palette roles: green scope, white aircraft,
cyan on the ground, red for emergencies, grey trails.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, PixelCanvas, SourceView, TermProfile
from ttywall.plugins._adsb import (ALT_GROUND, F_EMERG, NM_KM, Aircraft, AutoRange, decode, dist_unit, draw_list, draw_via,
                                   filtered, fmt_dist, from_dist, label_data, range_steps_km, to_dist, trails_of,
                                   aircraft_fg)
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, fmt_age, notice

C_BRIGHT_GREEN = 10
C_TRAIL, C_TRAIL_OLD = C_GREY, C_DIM
LIST_W = 46
MIN_SCOPE = (30, 12)  # below this the scope is unreadable: the compact list is drawn instead
NICE_STEPS = (1, 2, 5, 10, 25, 50, 100)
P_RING, P_TICK, P_TRAIL, P_LEADER, P_TARGET, P_ALERT = 0, 1, 2, 3, 4, 5


# ---- geometry ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scope:
    """Where the circle sits in a ``w`` x ``h`` cell area: centre pixel, radius (horizontal pixels) and the pixel
    shape (``vpc`` pixel rows per cell row; ``yscale`` vertical pixels per horizontal pixel of the same length)."""

    w: int
    h: int
    vpc: int
    yscale: float
    cx: int
    cy: int
    radius: int

    def project(self, e: float, n: float, range_km: float) -> tuple[int, int]:
        """Pixel of an east/north offset (km) for a scope of ``range_km`` radius."""
        k = self.radius / range_km
        return round(self.cx + e * k), round(self.cy - n * k * self.yscale)

    def cell(self, x: int, y: int) -> tuple[int, int]:
        return x, y // self.vpc

    def ring_rows(self) -> float:
        """Half the circle's height in cell rows."""
        return self.radius * self.yscale / self.vpc


def plan_scope(w: int, h: int, half: bool) -> Scope | None:
    """The circle for a ``w`` x ``h`` cell area, with room for the compass letters, or None when it is too small."""
    vpc, ys = (2, 1.0) if half else (1, 0.5)
    r = min((w - 1) // 2 - 3, int((h // 2 - 1.5) * vpc / ys))
    if r < 6:
        return None
    return Scope(w, h, vpc, ys, w // 2, (h // 2) * vpc, r)


def ring_step(range_value: float) -> float:
    """A round distance between rings (in display units): the largest nice step that gives at least 3 rings."""
    for s in reversed(NICE_STEPS):
        if range_value / s >= 3:
            return float(s)
    return range_value / 3


def ring_values(range_value: float, rings: int | None) -> list[float]:
    """Ring distances (display units), inner first, the last one being the range itself."""
    if rings:
        return [range_value * k / rings for k in range(1, rings + 1)]
    step = ring_step(range_value)
    n = max(1, int(range_value / step + 1e-6))
    vals = [step * k for k in range(1, n + 1)]
    if abs(vals[-1] - range_value) > 1e-6:
        vals.append(range_value)
    return vals


OCTANTS = ((0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1))  # N NE E SE S SW W NW


def leader_cell(track: float) -> tuple[int, int, str]:
    """For the stock font: the neighbouring cell (dx, dy) in the direction of travel and its glyph kind (``v`` |,
    ``h`` -, ``/``, ``\\``): eight directions, as on a real scope."""
    k = int(((track % 360) + 22.5) // 45) % 8
    dx, dy = OCTANTS[k]
    return dx, dy, ("v", "/", "h", "\\", "v", "/", "h", "\\")[k]


# ---- label placement --------------------------------------------------------------------------------------------


class Occupancy:
    """Which cells of the scope are taken (targets, leaders, compass letters, other labels)."""

    def __init__(self, w: int, h: int) -> None:
        self.w, self.h = w, h
        self._m = bytearray(w * h)

    def free(self, x: int, y: int, w: int, h: int) -> bool:
        if x < 0 or y < 0 or x + w > self.w or y + h > self.h:
            return False
        return not any(self._m[(y + j) * self.w + x : (y + j) * self.w + x + w].count(1) for j in range(h))

    def mark(self, x: int, y: int, w: int = 1, h: int = 1) -> None:
        for j in range(max(0, y), min(self.h, y + h)):
            for i in range(max(0, x), min(self.w, x + w)):
                self._m[j * self.w + i] = 1


def label_rect(tx: int, ty: int, w: int, lines: int, corner: int) -> tuple[int, int, int, int]:
    """The cells of a label of ``w`` x ``lines`` next to the target cell (tx, ty): corner 0 = right and above,
    1 = right and below, 2 = left and above, 3 = left and below; one free cell is left for the leader."""
    x = tx + 2 if corner in (0, 1) else tx - 1 - w
    y = ty if lines == 1 else (ty - 1 if corner in (0, 2) else ty)
    return x, y, w, lines


def place_label(occ: Occupancy, tx: int, ty: int, w: int, lines: int, sticky: int | None = None) -> int | None:
    """Mark and return the corner (0-3) of the first free spot, the ``sticky`` corner first (a label keeps its
    place while it is free, so labels do not hop from update to update); None when there is no room."""
    order = ([sticky] if sticky is not None else []) + [c for c in (0, 1, 2, 3) if c != sticky]
    for c in order:
        x, y, ww, hh = label_rect(tx, ty, w, lines, c)
        if occ.free(x - 1, y, ww + 2, hh):  # a blank cell between neighbouring blocks
            occ.mark(x, y, ww, hh)
            return c
    return None


_STICKY: "OrderedDict[tuple[Any, ...], dict[str, int]]" = OrderedDict()
_STICKY_MAX = 64


def clear_sticky() -> None:
    """Forget every remembered label corner (tests)."""
    _STICKY.clear()


def _sticky_for(key: tuple[Any, ...]) -> dict[str, int]:
    d = _STICKY.pop(key, {})
    _STICKY[key] = d
    while len(_STICKY) > _STICKY_MAX:
        _STICKY.popitem(last=False)
    return d


# ---- the widget -------------------------------------------------------------------------------------------------


def _range_km(o: Mapping[str, Any], f: Mapping[str, Any], units: str, acs: Sequence[Aircraft]) -> float:
    r = o.get("range", "auto")
    if isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0:
        return from_dist(float(r), units)
    auto = f.get("range_auto_km")
    if isinstance(auto, (int, float)) and auto > 0:
        return float(auto)
    return AutoRange(range_steps_km(units)).update(0, [a.dist_km for a in acs if a.has_pos])


class RadarWidget:
    """North-up radar scope, vector graphics rasterised into cells. Options: ``range`` (number in nm or km, or
    ``auto``), ``rings`` (count; default round distances), ``labels`` (``full`` | ``callsign`` | ``off``),
    ``max_labels``, ``trails``, ``lead`` (minutes of travel the leader shows), ``hide_ground``, ``list`` (``auto`` |
    ``right`` | ``off``: the flight list on the right of the scope)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "range": {"anyOf": [{"enum": ["auto"]}, {"type": "number", "exclusiveMinimum": 0}], "default": "auto",
                  "title": "Range (nm or km, or auto)"},
        "rings": {"type": "integer", "minimum": 1, "maximum": 10, "title": "Number of range rings"},
        "labels": {"enum": ["full", "callsign", "off"], "default": "full", "title": "Data blocks"},
        "max_labels": {"type": "integer", "minimum": 0, "default": 30, "title": "Most data blocks"},
        "trails": {"type": "boolean", "default": True, "title": "Trails"},
        "lead": {"type": "number", "minimum": 0, "maximum": 10, "default": 1, "title": "Leader line (minutes)"},
        "hide_ground": {"type": "boolean", "default": False, "title": "Hide aircraft on the ground"},
        "list": {"enum": ["auto", "right", "off"], "default": "auto", "title": "Flight list on the right"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "tracks" not in f:
            notice(canvas, view, "no data")
            return
        o = self.o
        mode = str(o.get("list") or "auto")
        lw = 0
        if mode == "right" or (mode == "auto" and canvas.w >= 110 and canvas.h >= 20):
            lw = min(LIST_W, canvas.w * 2 // 5) if mode == "right" else LIST_W
        sw = canvas.w - (lw + 1 if lw else 0)
        scope = plan_scope(sw, canvas.h, canvas.glyphs.half_blocks)
        if scope is None or sw < MIN_SCOPE[0] or canvas.h < MIN_SCOPE[1]:
            if f.get("no_home") and canvas.h >= 3:  # compact fallback, with the same note on its last row
                draw_list(canvas.sub(0, 0, canvas.w, canvas.h - 1), view, o)
                canvas.text_ellipsis(0, canvas.h - 1, "set a location or use a receiver with GPS", canvas.w, C_YELLOW)
            else:
                draw_list(canvas, view, o)  # compact fallback
            return
        _draw_scope(canvas.sub(0, 0, sw, canvas.h), scope, view, o)
        if not lw and f.get("via") and not f.get("no_home"):  # else the flight list carries it
            draw_via(canvas.sub(0, 0, sw, canvas.h), f)
        if f.get("no_home"):
            canvas.text_ellipsis(0, canvas.h - 1, "set a location or use a receiver with GPS", sw, C_YELLOW)
        if lw:
            canvas.vline(sw, 0, canvas.h, "single", C_GREEN)
            draw_list(canvas.sub(sw + 2, 0, lw - 1, canvas.h), view, o)


def _draw_scope(c: Canvas, sc: Scope, view: SourceView, o: Mapping[str, Any]) -> None:
    f = view.facts
    units = str(f.get("units") or "aviation")
    half = c.glyphs.half_blocks
    all_acs = [a for a in decode(f) if not (o.get("hide_ground") and a.ground)]
    rng = _range_km(o, f, units, all_acs)
    rng_val = to_dist(rng, units)
    px = PixelCanvas(c.w, c.h, c.glyphs)
    occ = Occupancy(c.w, c.h)
    cx, cy, R, ys = sc.cx, sc.cy, sc.radius, sc.yscale
    ccol, crow = sc.cell(cx, cy)

    # rings, crosshair, ticks
    vals = ring_values(rng_val, int(o["rings"]) if o.get("rings") else None)
    for v in vals:
        r = round(R * v / rng_val)
        if r >= 2:
            px.circle(cx, cy, r, C_GREEN, P_RING)
    ry = round(R * ys)
    px.line(cx, cy - ry, cx, cy + ry, C_GREEN, P_RING, every=2)
    px.line(cx - R, cy, cx + R, cy, C_GREEN, P_RING, every=2)
    for deg in range(0, 360, 30):
        a = math.radians(deg)
        n = 5 if deg % 90 == 0 else 3
        x0, y0 = cx + R * math.sin(a), cy - R * math.cos(a) * ys
        x1, y1 = cx + (R - n) * math.sin(a), cy - (R - n) * math.cos(a) * ys
        px.line(round(x0), round(y0), round(x1), round(y1), C_BRIGHT_GREEN, P_TICK)

    # aircraft in range, farthest first so that near and alerting ones are drawn on top
    shown = [a for a in all_acs if a.has_pos and a.dist_km <= rng]
    outside = sum(1 for a in all_acs if a.has_pos and a.dist_km > rng)
    trails = trails_of(f) if o.get("trails", True) else {}
    lead_min = float(o.get("lead", 1) or 0)
    placed: list[tuple[Aircraft, int, int]] = []
    acells: set[tuple[int, int]] = set()  # cells holding a target or a leader: map text never covers them
    glyph_marks: list[tuple[int, int, str, int, bool]] = []
    for a in sorted(shown, key=lambda a: (-a.dist_km)):
        x, y = sc.project(a.e, a.n, rng)
        for k, (te, tn) in enumerate(trails.get(a.index, ())):
            tx_, ty_ = sc.project(te, tn, rng)
            px.set(tx_, ty_, C_TRAIL if k >= len(trails[a.index]) // 2 else C_TRAIL_OLD, P_TRAIL)
        fg = aircraft_fg(a)
        lead_fg = C_GREY if fg == C_WHITE else fg  # a shade below the target, so the target stands out
        pri = P_ALERT if a.emergency else P_TARGET
        moving = a.track >= 0 and a.gs >= 5
        if half:
            tx, ty = x, y // 2
            if moving:
                length = max(3, min(8, round(a.gs * NM_KM * lead_min / 60 / rng * R)))
                sy = 2 * ty if math.cos(math.radians(a.track)) > 0 else 2 * ty + 1
                ex = x + length * math.sin(math.radians(a.track))
                ey = sy - length * math.cos(math.radians(a.track))
                if lead_min > 0:
                    px.line(x, sy, round(ex), round(ey), lead_fg, P_LEADER)
                    for s in range(length + 1):
                        cell = (round(x + (ex - x) * s / length), round(sy + (ey - sy) * s / length) // 2)
                        occ.mark(*cell)
                        acells.add(cell)
            px.disc_cell(tx, ty, fg, pri)
        else:
            tx, ty = x, y
            glyph_marks.append((x, y, "o", fg, a.emergency))
            if moving and lead_min > 0:
                dx, dy, kind = leader_cell(a.track)
                glyph_marks.append((x + dx, y + dy, kind, lead_fg, False))
                occ.mark(x + dx, y + dy)
                acells.add((x + dx, y + dy))
        occ.mark(tx, ty)
        acells.add((tx, ty))
        placed.append((a, tx, ty))

    px.flush(c)
    for x, y, kind, fg, bold in glyph_marks:
        ch = {"v": c.glyphs.single.v, "h": c.glyphs.single.h}.get(kind, kind)
        c.put(x, y, ch, fg, bold=bold)

    def map_text(x: int, y: int, t: str, fg: int, bold: bool = False) -> None:
        """Scope map text (bearings, ring distances, the centre mark) under the aircraft: a character whose cell
        holds a target or a leader is left out, as on a scope where traffic is drawn over the map."""
        for i, ch in enumerate(t):
            if (x + i, y) not in acells:
                c.put(x + i, y, ch, fg, bold=bold)

    # text: compass, bearings, ring distances, centre, legend
    ring_top = (cy - ry) // sc.vpc
    ring_bot = (cy + ry) // sc.vpc
    for ch, x, y in (("N", cx, ring_top - 1), ("S", cx, ring_bot + 1), ("E", cx + R + 2, crow), ("W", cx - R - 2, crow)):
        c.put(x, y, ch, C_BRIGHT_GREEN, bold=True)
        occ.mark(x, y)
    if R >= 14:
        rxc, ryc = R + 4, sc.ring_rows() + 1.4
        for deg in (30, 60, 120, 150, 210, 240, 300, 330):
            a = math.radians(deg)
            x, y = cx + round(rxc * math.sin(a)) - 1, crow - round(ryc * math.cos(a))
            if 0 <= x and x + 3 <= c.w and 0 <= y < c.h:
                map_text(x, y, f"{deg:03d}", C_GREEN)
                occ.mark(x, y, 3, 1)
    for v in vals:
        r = R * v / rng_val
        x, y = cx + 1, sc.cell(cx, round(cy + r * ys))[1]
        if r >= 3 and y < c.h:
            t = f"{v:g}"
            map_text(x, y, t, C_GREEN)
            occ.mark(x, y, len(t), 1)
    map_text(ccol, crow, "+", C_WHITE, bold=True)
    occ.mark(ccol, crow)
    legend = f"{rng_val:g} {dist_unit(units)}"
    c.text(0, 0, legend, C_BRIGHT_GREEN, bold=True)
    occ.mark(0, 0, len(legend), 1)
    n_line = f"{len(shown)} ac" + (f" +{outside} out" if outside else "")
    c.text(0, 1, n_line, C_GREEN)
    occ.mark(0, 1, len(n_line), 1)
    c.text(c.w - 4, 0, "N-UP", C_GREEN)
    occ.mark(c.w - 4, 0, 4, 1)

    # data blocks: emergencies first, then the nearest; the corner chosen last time first (sticky)
    mode = str(o.get("labels") or "full")
    if R < 9:
        mode = "off"
    elif R < 14 and mode == "full":
        mode = "callsign"
    if mode != "off":
        key = (view.source_id, c.w, c.h, c.glyphs.shades, half)
        sticky = _sticky_for(key)
        limit = int(o.get("max_labels", 30))
        keep: dict[str, int] = {}
        order = sorted(placed, key=lambda p: (not p[0].emergency, p[0].dist_km))
        for a, tx, ty in order[:limit]:
            name = a.callsign
            data = label_data(a, units)
            fg = aircraft_fg(a)
            w2 = max(len(name), len(data))
            corner = None
            if mode == "full":
                corner = place_label(occ, tx, ty, w2, 2, sticky.get(a.hex))
            lines = 2 if corner is not None else 1
            if corner is None:
                w2 = len(name)
                corner = place_label(occ, tx, ty, w2, 1, sticky.get(a.hex))
            if corner is None:
                continue
            keep[a.hex] = corner
            x, y, _, _ = label_rect(tx, ty, w2, lines, corner)
            right = corner in (0, 1)
            c.text(x if right else x + w2 - len(name), y, name, fg, bold=a.emergency)
            if lines == 2:
                c.text(x if right else x + w2 - len(data), y + 1, data, C_CYAN if not a.stale else C_DIM)
        sticky.clear()
        sticky.update(keep)

    # alerts and state at the bottom
    row = c.h - 1
    for a in sorted((a for a in decode(f) if a.emergency), key=lambda a: a.dist_km)[:3]:
        why = f"{a.squawk:04d}" if a.squawk >= 0 else "EMERG"
        c.text_ellipsis(0, row, f"! {why} {a.callsign}", min(c.w, 24), C_RED, bold=True)
        row -= 1
    if view.status.state.value != "fresh":
        age = fmt_age(view.age) if view.age is not None else "?"
        t = f"STALE {age}"
        c.text(c.w - len(t), c.h - 1, t, C_YELLOW, bold=True)
