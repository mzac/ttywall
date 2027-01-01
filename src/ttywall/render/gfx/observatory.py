"""The observatory page (#802): the graphics page ``graphics: {scene: observatory}``. Where the telescope points on the
sky and the time to the meridian, guiding, the sequence and the last frame when the source knows them, and the
equipment. All values come from ``render/obsmodel.py``; the star chart from ``render/obssky.py``. Read only: nothing
here acts on any equipment. Pillow only, no I/O.

Cards follow what the source has: no telescope, no sequence or no frame numbers means no such card and the others grow
into the room. A guide step draws the guiding parts again and leaves the rest."""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Callable, Hashable, Mapping, Sequence

from ttywall.render import obsmodel as M
from ttywall.render import obssky as S
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.tonight import MOON_C, PLANET_C

RA_C = P.CYAN
DEC_C = (240, 150, 200)
PLOT_BG = wx.mix(wx.CARD, wx.BG, 0.5)
TILE_BG = (24, 30, 41)
TOP, BOTTOM, GAP = 124, 1040, 16
AHEAD_H, BEHIND_H = 6.0, 3.0            # the target's path drawn after and before now, hours
FOOT = ("Read only: this page never moves the telescope  ·  \"Safe\" repeats the observatory's own safety monitor "
        "and is not a safety system")
Box = tuple[float, float, float, float]
Rect = tuple[int, int, int, int]


def _hits(b: Box, others: Sequence[Box]) -> bool:
    return any(b[0] < o[2] and b[2] > o[0] and b[1] < o[3] and b[3] > o[1] for o in others)


def _fit_size(c: wx.C, s: str, size: float, room: float, bold: bool = False, least: float = 0.5) -> tuple[str, float]:
    w = c.tw(s, size, bold)
    if w > room:
        size = max(size * least, size * room / w)
    return P.fit(c, s, size, room, bold), size


def ra_text(hours: float) -> str:
    m = int(round(hours * 600)) % (24 * 600)
    return f"{m // 600:02d}h {m % 600 / 10:04.1f}m"


def dec_text(deg: float) -> str:
    m = int(round(abs(deg) * 60))
    return f"{'−' if deg < 0 and m else '+'}{m // 60:02d}° {m % 60:02d}′"


def layout(m: M.Model) -> dict[str, Rect]:
    """The cards of the model and their rectangles."""
    if m.reason:
        return {"notice": (32, TOP, 1856, BOTTOM - TOP)}
    out: dict[str, Rect] = {}
    x = 32
    if m.mount is not None:
        out["pointing"] = (x, TOP, 668, BOTTOM - TOP)
        x += 668 + GAP
    w, h = 1888 - x, BOTTOM - TOP
    equip = bool(m.tiles) or m.alpaca_down
    guide = m.guide.present
    if m.sequence is None and m.frame is None:
        if guide and equip:
            out["guide"] = (x, TOP, w, 548)
            out["equipment"] = (x, TOP + 548 + GAP, w, h - 548 - GAP)
        elif guide:
            out["guide"] = (x, TOP, w, h)
        else:
            out["noguide"] = (x, TOP, w, 112)
            if equip:
                out["equipment"] = (x, TOP + 112 + GAP, w, h - 112 - GAP)
        return out
    left_w = (w - GAP) // 2
    rx, rw = x + left_w + GAP, w - GAP - left_w
    used = TOP
    top = "guide" if guide else "noguide"
    th = (420 if m.sequence is not None else 530) if guide else 112
    if m.sequence is None and not equip:
        th = h
    out[top] = (x, used, left_w, th)
    used += th + GAP
    if m.sequence is not None:
        out["sequence"] = (x, used, left_w, BOTTOM - used)
        if m.frame is not None:
            fh = 520 if equip else h
            out["frame"] = (rx, TOP, rw, fh)
            if equip:
                out["equipment"] = (rx, TOP + fh + GAP, rw, h - fh - GAP)
        elif equip:
            out["equipment"] = (rx, TOP, rw, h)
    else:
        out["frame"] = (rx, TOP, rw, h)
        if equip and used < BOTTOM:
            out["equipment"] = (x, used, left_w, BOTTOM - used)
    return out


def mount_state(c: wx.C, x: float, y: float, room: float, mt: M.Mount) -> None:
    """The mount's state as shape, word and a few words more."""
    word = mt.state.upper()
    col = {"tracking": wx.GOOD, "slewing": P.CYAN}.get(mt.state, wx.SOFT)
    if mt.level != "ok":
        col = P.level_colour(mt.level)
    w = c.tw(word, 16, True) + 54
    c.rect(x, y - 16, w, 32, wx.mix(col, wx.CARD, 0.82), r=16, outline=wx.mix(col, wx.CARD, 0.35), width=1.5)
    gx = x + 20
    if mt.level != "ok":
        P.sev_glyph(c, gx, y, 18, mt.level)
    elif mt.state == "tracking":
        c.circle(gx, y, 9, outline=col, width=2.5)
        c.circle(gx, y, 3.5, fill=col)
    elif mt.state == "slewing":
        for dx in (-8, 1):
            c.poly([(gx + dx, y - 7), (gx + dx + 9, y), (gx + dx, y + 7)], col)
    elif mt.state == "parked":
        c.rect(gx - 9, y - 9, 18, 18, None, r=3, outline=col, width=2)
        c.text(gx, y, "P", 13, col, anchor="mm", bold=True)
    else:
        for dx in (-6, 3):
            c.rect(gx + dx, y - 8, 4, 16, col)
    c.text(x + 36, y, word, 16, col, anchor="lm", bold=True)
    bits = []
    if mt.state == "tracking" and mt.rate:
        bits.append(mt.rate)
    if mt.pier:
        bits.append(f"pier side {mt.pier}")
    c.text(x + w + 18, y, P.fit(c, "  ·  ".join(bits), 17, room - w - 18), 17, wx.LABEL, anchor="lm")


# ---- the sky chart
def chart(c: wx.C, cx: float, cy: float, r: float, mt: M.Mount, sky: tuple[float, float] | None, *,
          bodies: Sequence[tuple[str, str, int, int]] = (), east_left: bool = True, stars_on: bool = True) -> None:
    """Polar chart: horizon = rim, zenith = centre. Stars, lines and the target's path only when the sky is known;
    a label is left out rather than put on the path or another label."""
    side = -1.0 if east_left else 1.0

    def at(az: float, alt: float) -> tuple[float, float]:
        rr = r * (90.0 - max(0.0, alt)) / 90.0
        a = math.radians(az)
        return cx + side * rr * math.sin(a), cy - rr * math.cos(a)

    c.circle(cx, cy, r, fill=PLOT_BG, outline=(92, 104, 126), width=2)
    for alt in (30, 60):
        c.circle(cx, cy, r * (90 - alt) / 90, outline=(44, 53, 70), width=1.3)
    P.dashed(c, [(cx, cy - r), (cx, cy + r)], (86, 98, 122), 1.5, 4, 7)
    for i, lab in enumerate(("N", "E", "S", "W")):
        px, py = wx.pol(cx, cy, r + 22, side * i * 90)
        c.text(px, py, lab, 22, wx.SOFT, anchor="mm", bold=True)
    for i, lab in enumerate(("NE", "SE", "SW", "NW")):
        px, py = wx.pol(cx, cy, r + 19, side * (45 + i * 90))
        c.text(px, py, lab, 13, wx.DIM, anchor="mm", bold=True)

    solid: list[Box] = []           # labels and markers: never covered
    lines: list[Box] = []           # the path and the meridian
    for k in range(int(2 * r / 6) + 1):
        lines.append((cx - 3, cy - r + 6 * k - 3, cx + 3, cy - r + 6 * k + 3))

    def place(text: str, size: float, col: tuple, spots: Sequence[tuple[float, float]]) -> None:
        """``text`` at the first free ``(left, centre)`` spot inside the circle; none free: no label."""
        tw = c.tw(text, size)
        for left, mid in spots:
            b = (left - 2, mid - size * 0.65, left + tw + 2, mid + size * 0.65)
            if all(math.hypot(px - cx, py - cy) < r - 3 for px in (b[0], b[2]) for py in (b[1], b[3])) \
                    and not _hits(b, solid) and not _hits(b, lines):
                solid.append(b)
                c.halo_text(left, mid + size * 0.36, text, size, col, PLOT_BG)
                return

    def around(px: float, py: float, text: str, size: float, gap: float) -> list[tuple[float, float]]:
        tw = c.tw(text, size)
        return [(px + gap, py), (px - gap - tw, py), (px - tw / 2, py + gap + size * 0.6),
                (px - tw / 2, py - gap - size * 0.6), (px + gap * 0.7, py + gap), (px - gap * 0.7 - tw, py + gap),
                (px + gap * 0.7, py - gap), (px - gap * 0.7 - tw, py - gap)]

    # the target's path: needs the sky's tilt; dim behind, dashed ahead, a tick on the meridian
    here = None if mt.alt is None or mt.az is None or mt.alt < 0 else at(mt.az, mt.alt)
    behind: list[tuple[float, float]] = []
    ahead: list[tuple[float, float]] = []
    tick: tuple[float, float] | None = None
    if sky is not None and mt.state == "tracking" and mt.h is not None and mt.dec is not None and here:
        for out, end, sign in ((behind, BEHIND_H, -1), (ahead, AHEAD_H, 1)):
            out.append(here)
            for k in range(1, int(end * 8) + 1):
                alt, az = S.altaz(mt.h + sign * k / 8, mt.dec, sky[0])
                if alt < 0:
                    break
                out.append(at(az, alt))
        if -AHEAD_H <= mt.h < 0:
            alt, az = S.altaz(0.0, mt.dec, sky[0])
            if alt > 0:
                tick = at(az, alt)
    for path in (behind, ahead):
        for (x0, y0), (x1, y1) in zip(path, path[1:]):
            n = int(math.hypot(x1 - x0, y1 - y0) // 6) + 1
            for j in range(n + 1):
                px, py = x0 + (x1 - x0) * j / n, y0 + (y1 - y0) * j / n
                lines.append((px - 4, py - 4, px + 4, py + 4))
    if here:
        solid.append((here[0] - 28, here[1] - 28, here[0] + 28, here[1] + 28))

    stars: dict[str, tuple[float, float, float]] = {}
    if sky is not None and stars_on:
        for name, ra, dec, mag in S.STARS:
            alt, az = S.altaz(sky[1] - ra, dec, sky[0])
            if alt > 1:
                stars[name] = (*at(az, alt), mag)
        for a, b in S.LINES:
            if a in stars and b in stars:
                c.line([stars[a][:2], stars[b][:2]], (44, 56, 78), width=1.3, round_cap=False)
        for px, py, mag in stars.values():
            rad = max(1.4, 4.4 - 0.85 * (mag + 1.5))
            c.circle(px, py, rad, fill=(214, 220, 234) if mag < 2.2 else (150, 160, 180))
            solid.append((px - rad, py - rad, px + rad, py + rad))
    # the Moon (a disc in a ring) and the planets (diamonds) of the sky source: told apart by shape and name
    marks: list[tuple[str, str, float, float]] = []
    for name, kind, alt, az in bodies:
        px, py = at(az, alt)
        if kind == "moon":
            c.circle(px, py, 10, fill=MOON_C, outline=wx.TXT, width=1.5)
            rad = 11.0
        else:
            rad = 8.0
            c.poly([(px, py - rad), (px + rad, py), (px, py + rad), (px - rad, py)], PLANET_C)
        solid.append((px - rad, py - rad, px + rad, py + rad))
        marks.append((name, kind, px, py))
    if behind:
        c.line(behind, wx.mix(P.CYAN, PLOT_BG, 0.6), width=2.5)
    if ahead:
        P.dashed(c, ahead, P.CYAN, 2.5, 9, 7)
    if tick:
        c.line([(tick[0], tick[1] - 10), (tick[0], tick[1] + 10)], wx.TXT, width=2.5)
        text = f"meridian {mt.meridian_at}".strip()
        place(text, 15, wx.TXT, around(tick[0], tick[1], text, 15, 16))
    if here:
        px, py = here
        col = wx.SOFT if mt.state == "parked" else P.CYAN
        c.circle(px, py, 17, outline=col, width=3)
        for b in (0, 90, 180, 270):
            c.line([wx.pol(px, py, 11, b), wx.pol(px, py, 27, b)], col, width=3, round_cap=False)
        c.circle(px, py, 3, fill=wx.TXT)
        if mt.state == "slewing":       # a second ring: on the move
            for b in range(0, 360, 45):
                c.line([wx.pol(px, py, 33, b), wx.pol(px, py, 33, b + 22)], col, width=2.5, round_cap=False)
        if mt.target:
            name = P.fit(c, mt.target, 20, r)
            tw = c.tw(name, 20)
            place(name, 20, wx.TXT, [(px + 32, py - 8), (px - 32 - tw, py - 8), (px - tw / 2, py - 42),
                                     (px - tw / 2, py + 42)])
    for name, kind, px, py in marks:
        if name != mt.target:
            spots = [p for gap in [13, 24, 38] for p in around(px, py, name, 14, gap)]     # the path may be near
            place(name, 14, MOON_C if kind == "moon" else PLANET_C, spots)
    for alt in (30, 60):            # ring labels at the first bearing that is free
        text = f"{alt}°"
        rr = r * (90 - alt) / 90
        tw = c.tw(text, 13)
        place(text, 13, wx.LABEL, [(px - tw / 2, py) for px, py in
                                   (wx.pol(cx, cy, rr, b) for b in (188, 172, 215, 145, 250, 110, 320, 40))])
    if here is None and mt.alt is not None and mt.alt < 0:
        place("pointing below the horizon", 18, wx.SOFT, [(cx - c.tw("pointing below the horizon", 18) / 2,
                                                          cy + r * 0.4)])
    for name in S.NAMED:
        if name in stars:
            place(name, 13, wx.DIM, around(stars[name][0], stars[name][1], name, 13, 9))


# ---- guiding
def _guide_card(c: wx.C, r: Rect, g: M.Guide) -> None:
    x, y, w, h = r
    unit = "arc seconds" if g.unit == "arcsec" else "pixels"
    note = "" if g.down else f"last {g.span // 60} min  ·  {unit}"
    P.card(c, x, y, w, h, "Guiding", note, level=g.level)

def guide_top(c: wx.C, r: Rect, g: M.Guide, slewing: bool) -> None:
    x, y, w, h = r
    _guide_card(c, r, g)
    if g.down:
        return
    lost = g.state == "star lost"
    live = g.state == "guiding" and not slewing
    word = ("Paused while slewing" if slewing else "Star lost" if lost else "Settling" if g.settling
            else g.state.capitalize() or "State unknown")
    col = P.level_colour(g.level) if g.level != "ok" else wx.TXT if live else wx.SOFT
    if lost and g.lost_for is not None:
        word += f" for {g.lost_for // 5 * 5} s"
    c.caps(x + 22, y + 66, "RMS total" if live else "RMS total, last values" if g.total is not None else
           "RMS total", 13)
    value = "–" if g.total is None else f"{g.total:.2f}"
    c.text(x + 22, y + 146, value, 88, wx.TXT if live else wx.LABEL, anchor="ls")
    vw = c.tw(value, 88)
    c.text(x + 30 + vw, y + 146, "″" if g.unit == "arcsec" else "px", 40, wx.LABEL, anchor="ls")
    lx = x + max(300, vw + 100)
    for i, (name, val, colr, th) in enumerate((("RA", g.ra, RA_C, 6), ("Dec", g.dec, DEC_C, 2.5))):
        yy = y + 98 + i * 40
        c.rect(lx, yy - th / 2, 28, th, colr, r=1)
        shown = "–" if val is None else f"{val:.2f}{'″' if g.unit == 'arcsec' else ' px'}"
        c.text(lx + 40, yy + 8, f"{name}  {shown}", 26, wx.TXT if live else wx.LABEL, anchor="ls")
    t, size = _fit_size(c, word, 24, w - 60 if w < 800 else 320, True)
    if g.level != "ok":
        P.sev_glyph(c, x + 34, y + 172, 22, g.level)
    c.text(x + (54 if g.level != "ok" else 22), y + 180, t, size, col, bold=True)
    if w >= 980:        # room for the counts of the window
        for i, (label, val) in enumerate((("Frames", g.samples), ("Dithers", g.dithers), ("Star lost", g.lost))):
            sx = x + w - 420 + i * 140
            c.caps(sx, y + 84, label, 12)
            c.text(sx, y + 130, str(val), 36, wx.TXT if live else wx.LABEL)

def guide_graph(c: wx.C, r: Rect, g: M.Guide, slewing: bool, *, card: bool = True) -> None:
    x, y, w, h = r
    if card:
        _guide_card(c, r, g)
    if g.down:
        cy = y + 198 + (h - 198) / 2            # the middle of the graph's part
        P.sev_glyph(c, x + w / 2, cy - 50, 56, "unknown")
        c.text(x + w / 2, cy + 20, "PHD2 not reachable", 34, wx.TXT, anchor="ms", bold=True)
        c.text(x + w / 2, cy + 58, "Nothing is known about guiding.", 19, wx.LABEL, anchor="ms")
        return
    gx0, gx1, gt, gb = x + 62, x + w - 24, y + 210, y + h - 40
    mid, sc = (gt + gb) / 2, (gb - gt) / 4.0        # fixed scale: plus/minus 2
    c.rect(gx0, gt, gx1 - gx0, gb - gt, (13, 17, 25), r=6)
    c.rect(gx0, mid - sc, gx1 - gx0, 2 * sc, (18, 25, 36))
    for v in (-2, -1, 0, 1, 2):
        yy = mid - v * sc
        c.line([(gx0, yy), (gx1, yy)], (38, 47, 64) if v else (70, 82, 104), width=1, round_cap=False)
        c.text(gx0 - 10, yy, f"{v:+d}" if v else "0", 14, wx.LABEL, anchor="rm")
    c.text(gx0, gb + 24, f"-{g.span // 60} min", 14, wx.LABEL, anchor="ls")
    c.text((gx0 + gx1) / 2, gb + 24, f"-{g.span / 120:g}", 14, wx.LABEL, anchor="ms")
    c.text(gx1, gb + 24, "now", 14, wx.LABEL, anchor="rs")
    if not g.history:
        c.text((gx0 + gx1) / 2, mid - sc / 2, "no guide frames yet", 22, wx.LABEL, anchor="mm")
        return
    pts = [p for p in g.history if p[0] >= -g.span]

    def px(when: float) -> float:
        return gx1 + when / g.span * (gx1 - gx0)

    def py(v: float) -> float:
        return mid - max(-2.0, min(2.0, v)) * sc

    steps = sorted(b[0] - a[0] for a, b in zip(pts, pts[1:]))
    gap = max(10.0, 3 * steps[len(steps) // 2]) if steps else 10.0
    runs: list[list[tuple[float, float, float, int]]] = []
    for p in pts:
        if not runs or p[0] - runs[-1][-1][0] > gap:
            runs.append([])
        runs[-1].append(p)
    for p in pts:
        if p[3] == 2:
            P.dashed(c, [(px(p[0]), gt), (px(p[0]), gb)], wx.LABEL, 1.5, 4, 5)
            if px(p[0]) < gx1 - 50:
                c.text(px(p[0]) + 6, gb - 8, "dither", 13, wx.LABEL)
    dim = slewing or g.state != "guiding"
    for i, col, width in ((2, DEC_C, 1.4), (1, RA_C, 2.6)):
        col = wx.mix(col, wx.CARD, 0.5) if dim else col
        for run in runs:
            if len(run) > 1:
                c.line([(px(p[0]), py(p[i])) for p in run], col, width=width, round_cap=False)
            else:
                c.circle(px(run[0][0]), py(run[0][i]), width, fill=col)
    for a, b in zip(runs, runs[1:]):        # a gap: no star, or nothing measured
        if px(b[0][0]) - px(a[-1][0]) > 70:
            c.text((px(a[-1][0]) + px(b[0][0])) / 2, gt + 18, "no frames", 13, wx.LABEL, anchor="mm")


def fine(m: M.Model) -> M.Model:
    """The model with the mount no finer than the picture shows, else every poll would draw the card again."""
    mt = m.mount
    if mt is None:
        return m
    values = {k: None if v is None else round(v, digits) for k, v, digits in (
        ("alt", mt.alt, 1), ("az", mt.az, 1), ("ra", mt.ra, 3), ("dec", mt.dec, 2), ("h", mt.h, 2))}
    return replace(m, mount=replace(mt, **values))


class SkyTracker:
    """The tilt and the turn of the sky as one pointing of a tracking mount tells them; kept in memory only."""

    def __init__(self) -> None:
        self._tilt: float | None = None
        self._turn: tuple[float, float] | None = None       # (sidereal time in hours, at this epoch)

    def update(self, m: M.Model, t: float, read_at: float | None) -> tuple[float, float] | None:
        """``(tilt, sidereal time)`` of the chart, rounded to the minute it is redrawn at; None until one pointing
        of a tracking mount has told them."""
        mt = m.mount
        if mt is None:
            return None
        t = t // 60 * 60
        if mt.state == "tracking" and None not in (mt.h, mt.dec, mt.alt, mt.az, mt.ra):
            tilt = S.tilt(mt.h, mt.dec, mt.alt, mt.az)
            if tilt is not None and (self._tilt is None or abs(tilt - self._tilt) > 0.3):   # not for rounding noise
                self._tilt = round(tilt, 1)
            self._turn = ((mt.ra + mt.h) % 24, t if read_at is None else read_at)
        if self._tilt is None or self._turn is None:
            return None
        lst, at = self._turn
        return self._tilt, round((lst + (t - at) * S.SIDEREAL_HOURS_PER_S) % 24, 2)


class ObservatoryScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, title: str = "", tz: str = "UTC", hour_format: str = "24h",
                 east: str = "left", stars: bool = True, source: str = "", sky: str = "", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.title, self.tz, self.hour_format, self.source = title, tz, hour_format, source
        self.east_left = east != "right"
        self.stars = bool(stars)
        self.sky_source = sky
        self.tracker = SkyTracker()
        self._companions: dict[str, Any] = {}

    def set_companions(self, views: Mapping[str, Any]) -> None:
        self._companions = dict(views)

    # ---- the model: the source's values, the sky source and the sky around the pointing
    def model(self, view: Any, t: float) -> Hashable:
        m = M.build(view, t, tz=self.tz, hour_format=self.hour_format, source=self.source, sky_source=self.sky_source,
                    sky_view=self._companions.get("sky"))
        sky = self.tracker.update(m, t, view.status.last_ok if view is not None else None)
        return fine(m), sky

    # ---- parts
    def parts(self, model: Any) -> list[tuple[str, Rect, Hashable, Callable[[wx.C], None]]]:
        m, sky = model
        cards = layout(m)
        head = (m.clock, m.weekday, m.date, m.source, m.age, m.tz, m.reason, self._strip(m), m.alarms)
        out: list[tuple[str, Rect, Hashable, Callable[[wx.C], None]]] = [
            ("header", (0, 0, 1920, 116), head, lambda c: self._header(c, m)),
            ("footer", (0, 1048, 1920, 24), (), lambda c: P.footer(c, FOOT))]
        for name, rect in cards.items():
            x, y, w, h = rect
            if name == "notice":
                out.append((name, rect, m.reason, lambda c, r=rect: self._notice(c, r, m.reason)))
            elif name == "pointing":
                mt = m.mount
                assert mt is not None
                key = (mt, sky, w, m.sky, m.sky_note)
                out.append((name, rect, key, lambda c, r=rect, mt=mt: self._pointing(c, r, mt, sky, m.sky,
                                                                                     m.sky_note)))
            elif name == "guide":
                g = m.guide
                slewing = m.mount is not None and m.mount.state == "slewing"
                head_h = 198
                top_key = (g.down, g.state, g.settling, g.unit, g.total, g.ra, g.dec, g.samples, g.dithers, g.lost,
                           None if g.lost_for is None else g.lost_for // 5, g.level, g.span, slewing, rect)
                out.append(("guide", (x, y, w, head_h), top_key,
                            lambda c, r=rect, s=slewing: guide_top(c, r, m.guide, s)))
                out.append(("graph", (x, y + head_h, w, h - head_h), (g.history, g.span, g.unit, g.down, g.level,
                                                                      g.state, slewing, rect),
                            lambda c, r=rect, s=slewing: guide_graph(c, r, m.guide, s)))
            elif name == "noguide":
                out.append((name, rect, rect, lambda c, r=rect: self._noguide(c, r)))
            elif name == "equipment":
                level = P.worst(t.level for t in m.tiles) if m.tiles else "unknown"
                out.append((name, rect, (m.tiles, m.alpaca_down, rect),
                            lambda c, r=rect, lv=level: self._equipment(c, r, m, lv)))
            elif name == "sequence":
                out.append((name, rect, (m.sequence, rect), lambda c, r=rect: self._sequence(c, r, m.sequence)))
            elif name == "frame":
                out.append((name, rect, (m.frame, rect), lambda c, r=rect: self._frame(c, r, m.frame)))
        return out

    # ---- header
    def _strip(self, m: M.Model) -> str:
        if m.reason:
            return ""
        out = []
        mt, g = m.mount, m.guide
        if mt is not None:
            out.append(f"MOUNT {mt.state.upper()}")
            if mt.alt is not None and mt.az is not None:
                out.append(f"ALT {mt.alt:.0f} AZ {mt.az:03.0f}")
            if mt.meridian_min is not None and mt.meridian_min >= 0:
                out.append(f"MERIDIAN {M.duration(mt.meridian_min)}")
        if g.present and not g.down and g.total is not None and g.state == "guiding" \
                and not (mt is not None and mt.state == "slewing"):
            out.append(f"GUIDE {g.total:.2f}{'″' if g.unit == 'arcsec' else ' px'}")
        for t in m.tiles:
            if t.kind == "camera" and t.value.endswith("°C"):
                out.append(f"CAM {t.value.replace(' °C', 'C')}")
                break
        s = m.sequence
        if s is not None and s.index is not None and s.total is not None:
            out.append(f"{s.filter} {s.index}/{s.total}".strip())
        if m.frame is not None and m.frame.hfr is not None:
            out.append(f"HFR {m.frame.hfr:.2f}")
        for t in m.tiles:
            if t.kind == "dome" and t.value != "-":
                out.append(f"ROOF {t.value.upper()}")
                break
        return "   ".join(out)

    def _header(self, c: wx.C, m: M.Model) -> None:
        age = "" if m.age is None else "just now" if m.age < 5 else f"{m.age} s ago" if m.age < 120 \
            else f"{M.duration(m.age // 60)} ago"
        info = "  ·  ".join(b for b in (f"source {m.source}" if m.source else "", age, f"times {m.tz}") if b)
        P.header(c, self.title or "Observatory", m.clock, m.weekday, m.date, live=not m.reason,
                 live_word=m.word, info=info, strip=self._strip(m), alarms=m.alarms,
                 quiet="alarms unknown" if m.reason else "no alarms")

    def _notice(self, c: wx.C, r: Rect, reason: str) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, level="unknown")
        P.sev_glyph(c, x + w / 2, y + h / 2 - 90, 72, "unknown")
        c.text(x + w / 2, y + h / 2 + 10, "No observatory data", 44, wx.TXT, anchor="ms", bold=True)
        c.text(x + w / 2, y + h / 2 + 58, P.fit(c, reason[:1].upper() + reason[1:], 26, w - 60), 26, wx.LABEL,
               anchor="ms")

    # ---- the telescope
    def _pointing(self, c: wx.C, r: Rect, mt: M.Mount, sky: tuple[float, float] | None,
                  bodies: Sequence[tuple[str, str, int, int]], sky_note: str) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Telescope points at", level=mt.level)
        if mt.state in ("unreachable", "disconnected"):
            if mt.state == "unreachable":       # a mount that is switched off by day is nothing to mark
                P.sev_glyph(c, x + w / 2, y + h / 2 - 90, 72, "unknown")
            title = "Alpaca server not reachable" if mt.state == "unreachable" else "Mount not connected"
            t, size = _fit_size(c, title, 36, w - 60, True)
            c.text(x + w / 2, y + h / 2 + 10, t, size, wx.TXT, anchor="ms", bold=True)
            c.text(x + w / 2, y + h / 2 + 52, "Nothing is known about where the telescope points.", 19, wx.LABEL,
                   anchor="ms")
            return
        rx = x + w - 22
        hero_w = 0.0
        if mt.state == "parked":
            c.text(rx, y + 112, "Parked", 64, wx.SOFT, anchor="rs")
            hero_w = c.tw("Parked", 64)
        elif mt.state == "slewing":
            c.text(rx, y + 112, "Slewing", 64, wx.TXT, anchor="rs")
            hero_w = c.tw("Slewing", 64)
        elif mt.meridian_min is not None:
            past = mt.meridian_min < 0
            c.caps(rx, y + 32, "Past meridian" if past else "Meridian in", 15, anchor="r")
            value = M.duration(mt.meridian_min)
            c.text(rx, y + 112, value, 72, wx.TXT, anchor="rs")
            hero_w = c.tw(value, 72)
            if mt.meridian_at:
                c.text(rx, y + 144, f"at {mt.meridian_at}", 18, wx.LABEL, anchor="rs")
        room = w - 44 - (hero_w + 24 if hero_w else 0)
        where = "" if mt.az is None else f"az {mt.az:03.0f}°  {M.compass(mt.az)}"
        coords = "" if mt.ra is None or mt.dec is None else f"RA {ra_text(mt.ra)}    Dec {dec_text(mt.dec)}"
        if mt.target:
            name, size = _fit_size(c, mt.target, 56, room, True)
            c.text(x + 22, y + 104, name, size, wx.TXT, bold=True)
            c.text(x + 24, y + 140, P.fit(c, mt.target_note, 22, room), 22, wx.SOFT)
            alt = "" if mt.alt is None else f"alt {mt.alt:.0f}°"
            c.text(x + 24, y + 172, P.fit(c, "   ".join(b for b in (alt, where) if b), 19, w - 44), 19, wx.LABEL)
        else:
            alt = "Altitude unknown" if mt.alt is None else f"Alt {mt.alt:.0f}°"
            alt, size = _fit_size(c, alt, 60, room, True)
            c.text(x + 22, y + 108, alt, size, wx.SOFT if mt.state == "parked" else wx.TXT, bold=True)
            c.text(x + 24, y + 144, P.fit(c, where, 24, room), 24, wx.SOFT)
        c.text(x + 24, y + 202 if mt.target else y + 182, coords, 19, wx.LABEL)
        radius = 290
        cx, cy = x + w / 2, y + 248 + radius
        chart(c, cx, cy, radius, mt, sky, bodies=bodies, east_left=self.east_left, stars_on=self.stars)
        if sky_note:
            c.text(x + w - 24, y + h - 62, P.fit(c, "no planets: " + sky_note, 15, w - 48), 15, wx.LABEL, anchor="rs")
        c.caps(x + 24, y + (228 if mt.target else 220), "east is left: the sky as you look up" if self.east_left else "east is right, as a map",
               11, wx.DIM, bold=False)
        mount_state(c, x + 22, y + h - 30, w - 44, mt)

    def _noguide(self, c: wx.C, r: Rect) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Guiding")
        c.text(x + 22, y + 80, "No guider connected", 28, wx.LABEL)

    # ---- equipment
    def _equipment(self, c: wx.C, r: Rect, m: M.Model, level: str) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Equipment", "read only", level="unknown" if m.alpaca_down else level)
        if m.alpaca_down:
            P.sev_glyph(c, x + w / 2, y + h / 2 - 40, 56, "unknown")
            t, size = _fit_size(c, "Alpaca server not reachable", 30, w - 50, True)
            c.text(x + w / 2, y + h / 2 + 30, t, size, wx.TXT, anchor="ms", bold=True)
            return
        inner_h = h - 52 - 18
        cols = 4 if w >= 900 else 2
        if cols == 4 and inner_h / max(1, math.ceil(len(m.tiles) / 4)) > 240:      # a tall card: larger tiles
            cols = 2
        most = max(1, int((inner_h + 8) // (68 + 8))) * cols
        tiles = list(m.tiles)
        if len(tiles) > most:
            hidden = tiles[most - 1:]
            tiles = tiles[:most - 1] + [M.Tile("more", "more", f"+{len(hidden)}", level=P.worst(t.level for t in hidden))]
        rows = max(1, math.ceil(len(tiles) / cols))
        tw, th = (w - 44 - (cols - 1) * 10) / cols, min(220.0, (inner_h - (rows - 1) * 8) / rows)
        for i, t in enumerate(tiles):
            self._tile(c, x + 22 + (i % cols) * (tw + 10), y + 52 + (i // cols) * (th + 8), tw, th, t)

    def _tile(self, c: wx.C, x: float, y: float, w: float, h: float, t: M.Tile) -> None:
        edge = P.level_colour(t.level) if t.level in ("warn", "crit", "unknown") else None
        c.rect(x, y, w, h, TILE_BG, r=10, outline=edge, width=2)
        c.caps(x + 14, y + 22, P.fit(c, t.label.upper(), 12, w - 60), 12)
        if t.level != "ok":
            P.sev_glyph(c, x + w - 20, y + 20, 22, t.level, TILE_BG)
        elif t.good:
            P.sev_glyph(c, x + w - 20, y + 20, 22, "ok", TILE_BG)
        tall = h >= 104
        size = min(60.0, max(24.0, h * (0.28 if tall else 0.32)))
        value, size = _fit_size(c, t.value, size, w - 28, False, 0.6)
        if tall:
            c.text(x + 14, y + h / 2 + size * 0.5, value, size, wx.TXT)
            c.text(x + 14, y + h - 16, P.fit(c, t.sub, 16, w - 28), 16, wx.LABEL)
        else:
            c.text(x + 14, y + h - 10, value, size, wx.TXT)
            room = w - 28 - c.tw(value, size) - 14
            parts = t.sub.split(" · ")
            while len(parts) > 1 and c.tw(" · ".join(parts), 14) > room:       # whole values or none: the last goes
                parts.pop()
            c.text(x + w - 14, y + h - 14, P.fit(c, " · ".join(parts), 14, room), 14, wx.LABEL, anchor="rs")

    # ---- sequence and last frame (only when the source publishes their facts)
    def _sequence(self, c: wx.C, r: Rect, s: M.Sequence_) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Sequence", P.fit(c, s.name, 13, w - 220))
        head = []
        if s.index is not None and s.total is not None:
            head.append(f"Exposure {s.index} of {s.total}")
        if s.filter:
            head.append(f"filter {s.filter}")
        c.caps(x + 22, y + 72, "  ·  ".join(head), 13)
        if s.elapsed is not None and s.exposure:
            c.text(x + 22, y + 134, str(s.elapsed), 64, wx.TXT, anchor="ls")
            c.text(x + 32 + c.tw(str(s.elapsed), 64), y + 134, f"of {s.exposure} s", 24, wx.LABEL, anchor="ls")
            c.rect(x + 22, y + 152, w - 44, 14, wx.TRACK, r=7)
            c.rect(x + 22, y + 152, max(1.0, (w - 44) * min(1.0, s.elapsed / s.exposure)), 14, P.CYAN, r=7)
        if s.ends_at:
            c.text(x + w - 22, y + 100, "ends about", 16, wx.LABEL, anchor="rs")
            c.text(x + w - 22, y + 134, s.ends_at, 34, wx.TXT, anchor="rs")
        bottom = y + h - (70 if s.left_min is not None else 16)
        step = 42
        fit = max(0, int((bottom - (y + 186)) // step))
        for i, (name, done, planned, seconds) in enumerate(s.rows[:fit]):
            yy = y + 188 + i * step
            cur = bool(name) and name == s.filter[:3]     # the rows carry at most three letters
            c.circle(x + 40, yy + 14, 15, fill=wx.SOFT if cur else wx.TRACK, outline=wx.TXT if cur else None, width=2)
            c.text(x + 40, yy + 14, name, 14, P.INK if cur else wx.SOFT, anchor="mm", bold=True)
            bx0, bx1 = x + 72, x + w - 180
            c.rect(bx0, yy + 8, bx1 - bx0, 12, wx.TRACK, r=6)
            if done:
                c.rect(bx0, yy + 8, max(12.0, (bx1 - bx0) * min(1.0, done / planned)), 12,
                       wx.TXT if cur else wx.LABEL, r=6)
            c.text(x + w - 22, yy + 21, f"{done} / {planned}", 20, wx.TXT if cur else wx.LABEL, anchor="rs")
            if seconds is not None:
                c.text(x + w - 106, yy + 20, f"{seconds} s", 14, wx.DIM, anchor="rs")
        if s.left_min is not None:
            ly, x0, x1 = y + h - 44, x + 22, x + w - 22
            span = max(1, s.left_min, s.meridian_left_min or 0)
            c.rect(x0, ly, x1 - x0, 10, wx.TRACK, r=5)
            P.dashed(c, [(x0, ly + 5), (x0 + (x1 - x0) * s.left_min / span, ly + 5)], P.CYAN, 3, 6, 5)
            c.circle(x0, ly + 5, 7, fill=wx.TXT)
            c.text(x0, ly + 30, "now", 14, wx.TXT, anchor="ls", bold=True)
            c.text(x1, ly + 30, f"{M.duration(s.left_min)} left", 14, wx.LABEL, anchor="rs")
            if s.meridian_left_min is not None:
                mx = x0 + (x1 - x0) * s.meridian_left_min / span
                c.line([(mx, ly - 7), (mx, ly + 17)], wx.TXT, width=2, round_cap=False)
                c.text(min(x1 - 40, max(x0 + 40, mx)), ly - 12, "meridian", 13, wx.SOFT, anchor="ms")

    def _frame(self, c: wx.C, r: Rect, fr: M.Frame) -> None:
        x, y, w, h = r
        P.card(c, x, y, w, h, "Last frame", fr.note)
        c.caps(x + 22, y + 76, "Star size (HFR)", 13)
        value = "–" if fr.hfr is None else f"{fr.hfr:.2f}"
        c.text(x + 22, y + 170, value, 96, wx.TXT, anchor="ls")
        c.text(x + 34 + c.tw(value, 96), y + 170, "px", 30, wx.LABEL, anchor="ls")
        for i, (label, v) in enumerate((("Stars", fr.stars), ("Background", fr.background))):
            xx = x + 22 + i * (w - 44) / 2
            c.caps(xx, y + 214, label, 13)
            c.text(xx, y + 270, "–" if v is None else f"{v:,}".replace(",", " "), 48, wx.TXT, anchor="ls")
        top, bottom = y + 296, y + h - 22
        if len(fr.history) < 2 or bottom - top < 90:
            return
        c.rect(x + 22, top, w - 44, bottom - top, (13, 17, 25), r=6)
        c.text(x + 36, top + 26, f"HFR, last {len(fr.history)} frames", 14, wx.LABEL)
        lo, hi = min(fr.history), max(fr.history)
        pad = max(0.1, (hi - lo) * 0.15)
        lo, hi = lo - pad, hi + pad
        pts = [(x + 70 + i / (len(fr.history) - 1) * (w - 120), bottom - 18 - (v - lo) / (hi - lo) * (bottom - top - 64))
               for i, v in enumerate(fr.history)]
        c.line(pts, wx.SOFT, width=2.5)
        for px, py in pts:
            c.circle(px, py, 3, fill=wx.SOFT)
        c.circle(pts[-1][0], pts[-1][1], 6, fill=wx.TXT)
        worst = max(range(len(pts)), key=lambda i: fr.history[i])
        c.text(pts[worst][0], pts[worst][1] - 10, f"{fr.history[worst]:.2f}", 14, wx.LABEL, anchor="ms")


# ---- pixel boxes (observatory.guiding, observatory.pointing) ------------------------------------------------------
def _no_data(c: wx.C, w: float, h: float, reason: str) -> None:
    P.card(c, 4, 4, w - 8, h - 8, level="unknown")
    P.sev_glyph(c, w / 2, h / 2 - 40, 56, "unknown")
    t, size = _fit_size(c, "No observatory data", 30, w - 40, True)
    c.text(w / 2, h / 2 + 30, t, size, wx.TXT, anchor="ms", bold=True)
    c.text(w / 2, h / 2 + 64, P.fit(c, reason[:1].upper() + reason[1:], 19, w - 40), 19, wx.LABEL, anchor="ms")


def guiding_picture(reason: str, g: M.Guide, slewing: bool, w: int, h: int) -> Any:
    """The picture of an ``observatory.guiding`` box of ``w`` x ``h`` pixels: the page's guiding card."""
    w, h = max(1, w), max(1, h)
    scale = min(w / 640, h / 460)
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    r = (4, 4, rw - 8, rh - 8)
    if reason:
        _no_data(c, rw, rh, reason)
    elif not g.present:
        P.card(c, *r, "Guiding")
        c.text(28, 88, "No guider connected", 28, wx.LABEL)
    else:
        guide_top(c, r, g, slewing)
        guide_graph(c, r, g, slewing, card=False)
    return c.done(w, h)


def pointing_picture(reason: str, mt: M.Mount | None, sky: tuple[float, float] | None, w: int, h: int, *,
                     east_left: bool = True, stars: bool = True) -> Any:
    """The picture of an ``observatory.pointing`` box of ``w`` x ``h`` pixels: the sky chart with the reticle, the
    target and the time to the meridian beside it (wide) or above it (tall)."""
    w, h = max(1, w), max(1, h)
    wide = w >= h * 1.3
    scale = max(0.3, min(w / 960, h / 540) if wide else min(w / 600, h / 760))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    if reason:
        _no_data(c, rw, rh, reason)
        return c.done(w, h)
    if mt is None:              # only a guider: calm, nothing is wrong
        P.card(c, 4, 4, rw - 8, rh - 8, "Telescope points at")
        c.text(28, 88, "No telescope connected", 28, wx.LABEL)
        return c.done(w, h)
    P.card(c, 4, 4, rw - 8, rh - 8, "Telescope points at", level=mt.level)
    if mt.state in ("unreachable", "disconnected"):
        word = "Alpaca server not reachable" if mt.state == "unreachable" else "Mount not connected"
        t, size = _fit_size(c, word, 32, rw - 40, True)
        c.text(rw / 2, rh / 2 + 10, t, size, wx.TXT, anchor="ms", bold=True)
        return c.done(w, h)
    name = mt.target or ("Altitude unknown" if mt.alt is None else f"Alt {mt.alt:.0f}°")
    where = "" if mt.az is None else f"az {mt.az:03.0f}°  {M.compass(mt.az)}"
    if mt.target and mt.alt is not None:
        where = f"alt {mt.alt:.0f}°   {where}"
    if mt.state in ("parked", "slewing"):
        label, value = "", mt.state.capitalize()
    elif mt.meridian_min is not None:
        label = "Past meridian" if mt.meridian_min < 0 else "Meridian in"
        value = M.duration(mt.meridian_min)
    else:
        label, value = "", ""
    if wide:
        r = min((rh - 120) / 2, rw * 0.27)
        cx, cy = r + 50, 44 + (rh - 44) / 2
        x = cx + r + 60
        room = rw - x - 24
        t, size = _fit_size(c, name, 52, room, True)
        c.text(x, 128, t, size, wx.TXT, bold=True)
        c.text(x, 166, P.fit(c, mt.target_note, 22, room), 22, wx.SOFT)
        c.text(x, 204, P.fit(c, where, 22, room), 22, wx.LABEL)
        if label:
            c.caps(x, rh / 2 + 16, label, 15)
        t, size = _fit_size(c, value, 84, room)
        c.text(x, rh / 2 + 104, t, size, wx.TXT, anchor="ls")
        mount_state(c, x, rh - 38, room, mt)
    else:
        room = rw - 48
        t, size = _fit_size(c, name, 46, room, True)
        c.text(24, 100, t, size, wx.TXT, bold=True)
        c.text(24, 134, P.fit(c, where, 22, room), 22, wx.SOFT)
        line = f"{label.lower()} {value}".strip()
        c.text(24, 168, P.fit(c, line[:1].upper() + line[1:], 22, room), 22, wx.LABEL)
        r = min((rw - 110) / 2, (rh - 190 - 100) / 2)
        cx, cy = rw / 2, 218 + r
        mount_state(c, 24, rh - 38, room, mt)
    if r >= 80:
        chart(c, cx, cy, r, mt, sky, east_left=east_left, stars_on=stars)
    return c.done(w, h)
