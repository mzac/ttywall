"""``ClockScene``: the full-screen studio clock (#164, docs/display-device.md "Graphics scenes"). A black face with a
ring of 60 radial LED ticks for the seconds (the elapsed ones lit, the leading one fading in over its second, the ring
sweeping clear at the top of the minute), twelve hour markers, big slanted seven-segment HH:MM with a softly breathing
colon, small seconds digits, the date, up to four zones, up to four indicator lamps and an optional countdown; or an
analog dial (``style: analog``) with a sweeping second hand. Round or square (``face``) ring. Generic broadcast look.

Built to be cheap: everything static (background, unlit ticks, hour markers, ghost segments) is one cached image; every
moving part is a *slot* (a rectangle, a hard-edged footprint and a painter) whose picture is cached per state, so a frame
pastes only the slots whose state changed. ``render(t)`` returns THE SAME OBJECT when no slot changed (the encoder then
sends nothing); the tolerant differ then finds only the tiles of the slots that changed: about a tick per frame.
Pillow only; true colour (the glow needs it), the same pipeline as the camera pages."""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Callable, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ttywall.core import clockopts as CO
from ttywall.render.gfx.scene import font, scene_colours

RGB = tuple[int, int, int]
LEVELS = 8              # brightness steps of a fading tick
COLON_STEPS = 4         # brightness steps of the colon (each step repaints two glowing dots: keep them few)
SWEEP = 0.55            # seconds the ring needs to clear at the top of the minute
SLANT = 0.17            # tan of the italic angle of the segment digits
SS = 4                  # supersampling of the sprites
GHOST = 0.13            # brightness of an unlit segment (ghost: true), a share of the digit's colour over the background
_SEGS = {"0": "ABCDEF", "1": "BC", "2": "ABGED", "3": "ABGCD", "4": "FGBC", "5": "AFGCD", "6": "AFGEDC", "7": "ABC",
         "8": "ABCDEFG", "9": "ABCDFG", "-": "G", " ": ""}


def mix(a: RGB, b: RGB, t: float) -> RGB:
    return (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t), round(a[2] + (b[2] - a[2]) * t))


def _breath(frac: float) -> float:
    """The colon's brightness over one second: bright for the first third, a soft fall to a glow, a soft rise back."""
    if frac < 0.30:
        return 1.0
    if frac < 0.50:
        return 1.0 - 0.75 * _smooth((frac - 0.30) / 0.20)
    if frac < 0.80:
        return 0.25
    return 0.25 + 0.75 * _smooth((frac - 0.80) / 0.20)


def _smooth(x: float) -> float:
    x = 0.0 if x < 0 else 1.0 if x > 1 else x
    return x * x * (3 - 2 * x)


# ---- sprites -----------------------------------------------------------------------------------------------------


def _glow(core: Image.Image, radius: float, gain: float) -> Image.Image:
    """``core`` (L) with a soft halo: the lighter of the core and a blurred copy scaled by ``gain``."""
    if radius <= 0:
        return core
    halo = core.filter(ImageFilter.GaussianBlur(radius)).point([min(255, int(i * gain)) for i in range(256)])
    return ImageChops.lighter(core, halo)


def _hard(mask: Image.Image, thr: int = 3) -> Image.Image:
    return mask.point([255 if i > thr else 0 for i in range(256)])


@lru_cache(maxsize=4096)
def _poly_mask(pts: tuple[tuple[float, float], ...], pad: int, glow_r: float) -> tuple[Image.Image, int, int]:
    """Anti-aliased mask (with glow) of one polygon: (mask, x0, y0) with the mask's top left at (x0, y0)."""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, y0 = math.floor(min(xs)) - pad, math.floor(min(ys)) - pad
    x1, y1 = math.ceil(max(xs)) + pad, math.ceil(max(ys)) + pad
    big = Image.new("L", ((x1 - x0) * SS, (y1 - y0) * SS), 0)
    ImageDraw.Draw(big).polygon([((x - x0) * SS, (y - y0) * SS) for x, y in pts], fill=255)
    core = big.resize((x1 - x0, y1 - y0), Image.Resampling.BOX)
    return _glow(core, glow_r, 0.6), x0, y0


def rot_rect(cx: float, cy: float, deg: float, r0: float, r1: float, width: float) -> tuple[tuple[float, float], ...]:
    """Corners of a rectangle from radius ``r0`` to ``r1`` along the direction ``deg`` (0 = up, clockwise)."""
    a = math.radians(deg)
    ux, uy = math.sin(a), -math.cos(a)
    px, py = -uy, ux
    hw = width / 2
    return tuple((cx + ux * r + px * s * hw, cy + uy * r + py * s * hw) for r, s in ((r0, -1), (r1, -1), (r1, 1), (r0, 1)))


def _seg_polys(ch: str, dw: float, dh: float) -> list[list[tuple[float, float]]]:
    t = max(2.0, dh * 0.125)
    gp = max(0.8, t * 0.10)
    ga = gp + t * 0.34          # the horizontals start a little further out: a clear diagonal gap at every corner
    h = t / 2

    def hseg(y: float) -> list[tuple[float, float]]:
        x0, x1 = h + ga, dw - h - ga
        return [(x0 - h, y), (x0, y - h), (x1, y - h), (x1 + h, y), (x1, y + h), (x0, y + h)]

    def vseg(x: float, y0: float, y1: float) -> list[tuple[float, float]]:
        y0, y1 = y0 + gp + h, y1 - gp - h
        return [(x, y0 - h), (x + h, y0), (x + h, y1), (x, y1 + h), (x - h, y1), (x - h, y0)]

    mid = dh / 2
    table = {"A": hseg(h), "G": hseg(mid), "D": hseg(dh - h), "F": vseg(h, h, mid), "B": vseg(dw - h, h, mid),
             "E": vseg(h, mid, dh - h), "C": vseg(dw - h, mid, dh - h)}
    return [table[s] for s in _SEGS.get(ch, "")]


def _shear(poly: Sequence[tuple[float, float]], dh: float, ox: float, oy: float) -> list[tuple[float, float]]:
    return [(x + (dh - y) * SLANT + ox, y + oy) for x, y in poly]


class SegGlyphs:
    """Seven-segment glyph masks of one size: ``lit(ch)`` (with glow), ``ghost()`` (all segments, no glow), ``foot``
    (hard footprint of the widest lit glyph), ``size`` of the cell including the glow padding, ``colon`` likewise."""

    def __init__(self, dh: int, glow: bool) -> None:
        self.dh = max(6, int(dh))
        self.dw = max(4, round(self.dh * 0.58))
        self.shear = self.dh * SLANT
        self.cell_w = math.ceil(self.dw + self.shear)
        self.glow_r = max(1.2, self.dh * 0.04) if glow else 0.0
        self.pad = (math.ceil(self.glow_r * 3) + 1) if glow else 1
        self.size = (self.cell_w + 2 * self.pad, self.dh + 2 * self.pad)
        self._lit: dict[str, Image.Image] = {}
        self._foot: Image.Image | None = None
        self._ghost: Image.Image | None = None

    def _draw(self, polys: list[list[tuple[float, float]]], glow: bool) -> Image.Image:
        w, h = self.size
        big = Image.new("L", (w * SS, h * SS), 0)
        d = ImageDraw.Draw(big)
        for p in polys:
            d.polygon([(x * SS, y * SS) for x, y in _shear(p, self.dh, self.pad, self.pad)], fill=255)
        core = big.resize((w, h), Image.Resampling.BOX)
        return _glow(core, self.glow_r, 0.55) if glow else core

    def lit(self, ch: str) -> Image.Image:
        m = self._lit.get(ch)
        if m is None:
            m = self._lit[ch] = self._draw(_seg_polys(ch, self.dw, self.dh), True)
        return m

    def ghost(self) -> Image.Image:
        if self._ghost is None:
            self._ghost = self._draw(_seg_polys("8", self.dw, self.dh), False)
        return self._ghost

    @property
    def foot(self) -> Image.Image:
        if self._foot is None:
            self._foot = _hard(self.lit("8"), 1)
        return self._foot

    @property
    def colon_w(self) -> int:
        return math.ceil(self.dh * 0.20) + 2 * self.pad

    def colon(self) -> Image.Image:
        key = ":"
        m = self._lit.get(key)
        if m is None:
            w, h = self.colon_w, self.size[1]
            t = max(2.0, self.dh * 0.125) * 1.15
            polys = []
            for fy in (0.30, 0.70):
                y = self.dh * fy
                x = (w - 2 * self.pad) / 2 + (self.dh - y) * SLANT
                polys.append([(x - t / 2, y - t / 2), (x + t / 2, y - t / 2), (x + t / 2, y + t / 2), (x - t / 2, y + t / 2)])
            big = Image.new("L", (w * SS, h * SS), 0)
            d = ImageDraw.Draw(big)
            for p in polys:
                d.polygon([((x + self.pad) * SS, (y + self.pad) * SS) for x, y in p], fill=255)
            m = self._lit[key] = _glow(big.resize((w, h), Image.Resampling.BOX), self.glow_r, 0.55)
        return m


# ---- slots -------------------------------------------------------------------------------------------------------


class Slot:
    """A rectangle of the picture whose look is a function of a small hashable key."""

    __slots__ = ("rect", "foot", "paint", "key", "cache")

    def __init__(self, rect: tuple[int, int, int, int], paint: Callable[[Image.Image, Any], None], blank: Any,
                 foot: Image.Image | None = None) -> None:
        self.rect, self.paint, self.key, self.foot = rect, paint, blank, foot
        self.cache: dict[Any, Image.Image] = {}


def _fit(text: str, w: int, h: int, bold: bool = True, hi: int = 400) -> int:
    lo, best = 6, 0
    while lo <= hi:
        mid = (lo + hi) // 2
        bb = font(mid, bold).getbbox(text)
        if bb[2] - bb[0] <= w and bb[3] - bb[1] <= h:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def _ellipse_mask(w: int, h: int, box: tuple[float, float, float, float], inner: tuple[float, float, float, float] | None = None
                  ) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    d.ellipse(box, fill=255)
    if inner is not None:
        d.ellipse(inner, fill=0)
    return m


def dash_border(d: "ImageDraw.ImageDraw", size: tuple[int, int], width: int, gap: object = (0, 0, 0)) -> None:
    """Cut gaps into an alert border of ``width`` pixels. The red night look (#799) does this to a border that is not
    critical: solid = critical, dashed = warning, so the two differ without colour."""
    w, h = size
    n = max(12, w // 48)
    for x in range(n, w - width, 2 * n):
        for y in (0, h - width):
            d.rectangle([x, y, min(x + n, w - width) - 1, y + width - 1], fill=gap)
    for y in range(n, h - width, 2 * n):
        for x in (0, w - width):
            d.rectangle([x, y, x + width - 1, min(y + n, h - width) - 1], fill=gap)


class ClockScene:
    night = False           # the red night look (#799)
    truecolour = True

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", style: str = "studio", face: str = "round",
                 seconds: str = "ring", date: bool = True, tz: str = "UTC",
                 digits: RGB = (255, 40, 30), seconds_ring: RGB = (255, 40, 30), hour_markers: RGB = (255, 40, 30),
                 seconds_digits: RGB | None = (255, 40, 30), unlit: RGB = (41, 6, 5), background: RGB = (0, 0, 0),
                 ghost: bool = False, glow: bool = True, alerts: bool = True, zones: Sequence[tuple[str, str]] = (),
                 lamps: Sequence[tuple] = (), countdown: tuple | None = None, hour_format: str = "24h",
                 tz_label: bool = True, ampm: RGB = (40, 240, 80), tc: Sequence = (), **_ignored: Any) -> None:
        self.size = (max(16, int(w)), max(16, int(h)))
        self.fmt = fmt
        self.tc = scene_colours(tc)               # accent colours: the theme's (#404) or the scene's own
        self.style, self.face, self.seconds, self.date, self.tz = style, face, seconds, bool(date), tz
        self.tz_label = bool(tz_label)
        self.c_ampm = ampm
        self.c_digits, self.c_ring, self.c_mark = digits, seconds_ring, hour_markers
        self.c_sdig, self.c_unlit, self.c_bg = seconds_digits, unlit, background
        self.ghost, self.glow, self.alerts = bool(ghost), bool(glow), bool(alerts)
        self.zones = [tuple(z) for z in zones][:CO.MAX_ZONES]
        self.lamps = [tuple(lp) for lp in lamps][:CO.MAX_LAMPS]       # (label, source, fact, item, on, colour)
        self.countdown = tuple(countdown) if countdown else None
        self.hour_format = hour_format if hour_format in ("12h", "24h") else "24h"
        self.alert = (0, 0, False, 0)
        self.flash = False
        self.lamp_states: list[bool | None] = [None] * len(self.lamps)
        self.slots: dict[str, Slot] = {}
        self._tick_levels = [0] * 60
        self._sec_cache: tuple[int, tuple] | None = None
        self._out: Image.Image | None = None
        self._dirty = True
        self._banner: tuple = ()                  # the message board's banner (#130), drawn over the top edge
        self._out_bkey: Any = None
        self._help: tuple | None = None
        self._hints: tuple = ((), "", "")
        self._out_hints: tuple = ((), "", "")
        self._out_help: tuple | None = None
        self._layout()
        self._static = Image.new("RGB", self.size, self.c_bg)
        self._build()
        self._canvas = self._static.copy()

    # ---- inputs (called under the pump lock) ------------------------------------------------------------------------
    def palette(self) -> bytes:
        return bytes(768)

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items: Any = (), note: str = "", message: str = "") -> None:
        """The keyboard hints ``(key, label, rank)``, the state note and the answer to the last key (#369). Drawn as a
        strip over the bottom edge; the clock's own layout does not move. The server passes nothing while the hints
        are hidden (``hints: off``, or ``auto`` before a key)."""
        self._hints = (tuple(items), str(note), str(message))

    def set_help(self, rows: Any = None) -> None:
        """Key help rows ``(keys, what)`` (the help, or the go-to page list, #273) drawn as a box over the clock."""
        self._help = tuple(rows) if rows else None

    def set_banner(self, banner: tuple = ()) -> None:
        """The message board's banner of this display: ``(severity, title, text, flash, more, id)`` or ``()`` (#130)."""
        self._banner = tuple(banner) if banner else ()

    def set_lamps(self, states: Sequence[bool | None]) -> None:
        """Lit (True), off (False) or unknown (None) per lamp, in the order of the ``lamps`` option."""
        self.lamp_states = (list(states) + [None] * len(self.lamps))[:len(self.lamps)]

    # ---- geometry -----------------------------------------------------------------------------------------------------
    def _layout(self) -> None:
        w, h = self.size
        m = 0.03 * h
        r_wide = 0.47 * h
        self.panels = w >= 1.45 * h and (w - 2 * r_wide) / 2 - m >= 0.2 * h
        self.strip = 0
        if self.panels:
            self.R = r_wide
            self.cx, self.cy = w / 2, h / 2
        else:
            self.strip = int(0.12 * h) if self.lamps else 0
            avail = h - self.strip
            self.R = 0.485 * min(w, avail)
            self.cx, self.cy = w / 2, avail / 2
        self.R = max(8.0, self.R)

    def _ring_point(self, deg: float, r: float) -> tuple[float, float]:
        """Point at ``r`` (a fraction of R) in the direction ``deg`` (0 up, clockwise). A square face puts it on a
        rounded square that touches the same radius on the axes (a 5-norm: the corners are round)."""
        a = math.radians(deg)
        ux, uy = math.sin(a), -math.cos(a)
        k = r * self.R
        if self.face == "square":
            k = k / (abs(ux) ** 5 + abs(uy) ** 5) ** 0.2
        return self.cx + ux * k, self.cy + uy * k

    # ---- the static picture and the slots -------------------------------------------------------------------------------
    def _paste_mask(self, img: Image.Image, colour: RGB, mask: Image.Image, x: int, y: int) -> None:
        img.paste(colour, (x, y), mask)

    def _tick_geom(self, i: int, marker: bool) -> tuple[tuple[tuple[float, float], ...], float]:
        R = self.R
        deg = i * 6.0
        if marker:
            r0, r1, width = 0.795, 0.895, max(2.0, 0.026 * R)
        else:
            r0, r1, width = 0.915, 0.975, max(1.6, 0.017 * R)
        p0, p1 = self._ring_point(deg, r0), self._ring_point(deg, r1)
        a = math.degrees(math.atan2(p1[0] - p0[0], -(p1[1] - p0[1])))      # the tick follows its own direction
        length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        mid = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
        poly = rot_rect(mid[0], mid[1], a, -length / 2, length / 2, width)
        return poly, width

    def _glow_r(self) -> float:
        return max(1.5, 0.012 * self.R) if self.glow else 0.0

    def _build(self) -> None:
        st = self._static
        gr = self._glow_r()
        pad = math.ceil(gr * 3) + 1 if self.glow else 1
        for i in range(60):
            poly, _ = self._tick_geom(i, False)
            core, cx0, cy0 = _poly_mask(tuple(poly), pad, 0.0)
            mask, x0, y0 = _poly_mask(tuple(poly), pad, gr)
            st.paste(self.c_unlit, (cx0, cy0), core)
            self._make_tick_slot(i, mask, x0, y0)
        for i in range(0, 60, 5):                                   # hour markers: always lit
            poly, _ = self._tick_geom(i, True)
            mask, x0, y0 = _poly_mask(tuple(poly), pad, gr)
            st.paste(self.c_mark, (x0, y0), mask)
        if self.style == "analog":
            self._build_analog()
        else:
            self._build_studio()
        self._build_chrome()

    def _make_tick_slot(self, j: int, mask: Image.Image, x0: int, y0: int) -> None:
        w, h = self.size
        rect = (max(0, x0), max(0, y0), min(w, x0 + mask.size[0]), min(h, y0 + mask.size[1]))
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            return
        dx, dy = rect[0] - x0, rect[1] - y0
        foot = _hard(mask).crop((dx, dy, dx + rect[2] - rect[0], dy + rect[3] - rect[1]))

        def paint(img: Image.Image, k: Any) -> None:
            if k:
                img.paste(self.c_ring, (-dx, -dy), mask.point([v * k // LEVELS for v in range(256)]))

        self.slots[f"t{j}"] = Slot(rect, paint, 0, foot)

    # studio ---------------------------------------------------------------------------------------------------------
    def _text_slot(self, name: str, rect: tuple[int, int, int, int], painter: Callable[[Image.Image, Any], None],
                   blank: Any = "") -> Slot:
        x, y, w, h = rect
        x, y = max(0, x), max(0, y)
        w, h = max(1, min(w, self.size[0] - x)), max(1, min(h, self.size[1] - y))
        s = self.slots[name] = Slot((x, y, x + w, y + h), painter, blank)
        return s

    def _build_studio(self) -> None:
        R, cx, cy = self.R, self.cx, self.cy
        w, h = self.size
        tiny = R < 60
        # vertical stack: digits, seconds digits, date, countdown (centred around the face centre)
        dh = max(8, round(0.36 * R))
        want_sdig = self.seconds != "off" and self.c_sdig is not None and not tiny
        sdh = max(6, round(0.15 * R)) if want_sdig else 0
        date_h = round(0.07 * R) if self.date and not tiny else 0
        tzl_h = round(0.055 * R) if self.tz_label and not tiny else 0
        ampm_h = round(0.075 * R) if self.hour_format == "12h" and not tiny else 0
        ampm_gap = 0.06 * R
        cd_h = round(0.08 * R) if self.countdown and not tiny else 0
        zones_inface = bool(self.zones) and not self.panels and not tiny
        zone_h = round(0.17 * R) if zones_inface else 0
        gap = 0.09 * R
        rows = [dh] + [x for x in (sdh, date_h, cd_h, zone_h) if x]
        total = sum(rows) + gap * (len(rows) - 1) + (tzl_h + 0.03 * R if tzl_h else 0) + (ampm_h + ampm_gap if ampm_h else 0)
        top = cy - total / 2 - (0.02 * R)
        if ampm_h:     # AM / PM above the digits, the current one lit (12h only)
            self._text_slot("ampm", (round(cx - 0.4 * R), round(top), round(0.8 * R), ampm_h), self._paint_ampm(ampm_h), "")
            top += ampm_h + ampm_gap
        # main digits
        self.g_main = SegGlyphs(dh, self.glow)
        g = self.g_main
        gap_x = 0.10 * dh
        total_w = 4 * g.cell_w + g.colon_w - 2 * g.pad + 4 * gap_x + 2 * g.pad
        x0 = cx - total_w / 2
        ytop = round(top) - g.pad
        self.main_cells: list[tuple[int, str]] = []                # (x, slot name)
        xs = x0
        order = ["d0", "d1", "colon", "d2", "d3"]
        for nm in order:
            if nm == "colon":
                cw = g.colon_w
                self._seg_slot(nm, round(xs), ytop, cw, g, colon=True)
                xs += cw - 2 * g.pad + gap_x
            else:
                self._seg_slot(nm, round(xs), ytop, g.size[0], g, colon=False)
                xs += g.cell_w + gap_x
        y = top + dh + gap
        # seconds digits
        self.g_sec = None
        if sdh:
            self.g_sec = SegGlyphs(sdh, self.glow)
            gs = self.g_sec
            tw = 2 * gs.cell_w + 0.12 * sdh
            sx = cx - tw / 2
            for k in range(2):
                self._seg_slot(f"s{k}", round(sx + k * (gs.cell_w + 0.12 * sdh)) - gs.pad, round(y) - gs.pad, gs.size[0], gs, colon=False,
                               colour=self.c_sdig)
            y += sdh + gap
        if date_h:
            self._text_slot("date", (round(cx - 0.62 * R), round(y), round(1.24 * R), date_h), self._paint_centred(date_h, self.c_digits, 0.62), "")
            y += date_h + (0.03 * R if tzl_h else gap)
        if tzl_h:      # the time zone, its own line under the date (#164 follow-up)
            self._text_slot("tzl", (round(cx - 0.62 * R), round(y), round(1.24 * R), tzl_h), self._paint_centred(tzl_h, self.c_digits, 0.5), "")
            y += tzl_h + gap
        if cd_h:
            self._text_slot("cd", (round(cx - 0.62 * R), round(y), round(1.24 * R), cd_h), self._paint_countdown(cd_h), "")
            y += cd_h + gap
        if zones_inface:
            self._build_zones_row(round(y), zone_h)
        elif self.zones and self.panels:
            self._build_zones_column()
        self._build_lamps()
        if self.ghost:
            for nm in ("d0", "d1", "d2", "d3"):
                self._ghost_into_static(nm, g, self.c_digits)
            if self.g_sec is not None:
                for k in range(2):
                    self._ghost_into_static(f"s{k}", self.g_sec, self.c_sdig or self.c_digits)
        if self.seconds == "hand":
            self._build_hand_ring()

    def _seg_slot(self, name: str, x: int, y: int, wcell: int, g: SegGlyphs, colon: bool,
                  colour: RGB | None = None) -> None:
        colour = colour or self.c_digits
        rect = (x, y, x + wcell, y + g.size[1])
        rect = (max(0, rect[0]), max(0, rect[1]), min(self.size[0], rect[2]), min(self.size[1], rect[3]))
        off = (rect[0] - x, rect[1] - y)

        if colon:
            mask = g.colon()
            foot = _hard(mask, 1)

            def paint(img: Image.Image, key: Any, mask: Image.Image = mask, colour: RGB = colour) -> None:
                lv = key / COLON_STEPS
                m = mask.point([int(i * lv) for i in range(256)])
                img.paste(colour, (-off[0], -off[1]), m)

            s = Slot(rect, paint, COLON_STEPS)
            s.foot = foot.crop((off[0], off[1], off[0] + rect[2] - rect[0], off[1] + rect[3] - rect[1]))
            self.slots[name] = s
            s.key = None            # painted by the first frame
            return
        foot = g.foot

        def paint(img: Image.Image, key: Any) -> None:
            if self.ghost:
                pass                  # the ghost segments are in the static picture
            if key != " ":
                img.paste(colour, (-off[0], -off[1]), g.lit(key))

        s = Slot(rect, paint, " ")
        s.foot = foot.crop((off[0], off[1], off[0] + rect[2] - rect[0], off[1] + rect[3] - rect[1]))
        self.slots[name] = s

    def _ghost_into_static(self, name: str, g: SegGlyphs, colour: RGB) -> None:
        """The unlit segments of a digit, faintly, in a dim shade of the digit's own colour (not the ring's)."""
        s = self.slots[name]
        x, y = s.rect[0], s.rect[1]
        gh = g.ghost()
        # the cell's origin is the slot's origin unless the slot was clipped at the picture's edge
        self._static.paste(mix(self.c_bg, colour, GHOST), (x, y), gh.crop((0, 0, s.rect[2] - x, s.rect[3] - y)))

    def _paint_centred(self, hpx: int, colour: RGB, dim: float) -> Callable[[Image.Image, Any], None]:
        def paint(img: Image.Image, key: Any) -> None:
            if not key:
                return
            fs = _fit(key, img.size[0], hpx, True) or 6
            d = ImageDraw.Draw(img)
            d.text((img.size[0] // 2, img.size[1] // 2), key, font=font(fs, True), fill=CO.scale(colour, dim) if dim < 1 else colour, anchor="mm")
        return paint

    def _paint_ampm(self, hpx: int) -> Callable[[Image.Image, Any], None]:
        """``AM / PM`` centred, the one ``key`` names in the AM/PM colour, the other and the slash a dim shade of it."""
        def paint(img: Image.Image, key: Any) -> None:
            if not key:
                return
            d = ImageDraw.Draw(img)
            f = font(max(8, round(hpx * 0.9)), True)
            parts = [("AM", key == "AM"), (" / ", False), ("PM", key == "PM")]
            widths = [d.textlength(t, font=f) for t, _ in parts]
            x = (img.size[0] - sum(widths)) / 2
            for (t, lit), wd in zip(parts, widths):
                d.text((x, img.size[1] // 2), t, font=f, fill=self.c_ampm if lit else CO.scale(self.c_ampm, 0.22), anchor="lm")
                x += wd
        return paint

    def _paint_countdown(self, hpx: int) -> Callable[[Image.Image, Any], None]:
        def paint(img: Image.Image, key: Any) -> None:
            if not key:
                return
            label, txt = key
            fs = _fit(f"{label}  {txt}", img.size[0], hpx, True) or 6
            ImageDraw.Draw(img).text((img.size[0] // 2, img.size[1] // 2), f"{label}  {txt}", font=font(fs, True),
                                     fill=self.c_sdig or self.c_digits, anchor="mm")
        return paint

    # zones and lamps --------------------------------------------------------------------------------------------------
    def _zone_painter(self, label_h: int, g: SegGlyphs, colour: RGB, align: str) -> Callable[[Image.Image, Any], None]:
        def paint(img: Image.Image, key: Any) -> None:
            if not key:
                return
            label, txt = key
            d = ImageDraw.Draw(img)
            fs = _fit(label or "X", img.size[0], label_h, True) or 6
            w, h = img.size
            d.text((w // 2, label_h // 2 + 1), label, font=font(min(fs, max(8, label_h)), True), fill=CO.scale(colour, 0.7), anchor="mm")
            tw = len(txt.replace(":", "")) * g.cell_w + g.colon_w - 2 * g.pad + 5 * 0.10 * g.dh
            x = (w - tw) / 2
            y = label_h + 2
            for ch in txt:
                if ch == ":":
                    img.paste(colour, (round(x) - g.pad // 1, y - g.pad), g.colon())
                    x += g.colon_w - 2 * g.pad + 0.10 * g.dh
                else:
                    if ch != " ":
                        img.paste(colour, (round(x) - g.pad, y - g.pad), g.lit(ch))
                    x += g.cell_w + 0.10 * g.dh
        return paint

    def _build_zones_row(self, y: int, zh: int) -> None:
        n = len(self.zones)
        R = self.R
        label_h = max(8, round(zh * 0.32))
        dh = max(6, zh - label_h - 4)
        chord = 1.0 * R
        cellw = chord / n
        g = SegGlyphs(min(dh, round(cellw * 0.25)), self.glow)
        self.g_zone = g
        label_h = max(8, min(label_h, round(cellw * 0.14)))
        for i in range(n):
            x = self.cx - chord / 2 + i * cellw
            self._text_slot(f"z{i}", (round(x), y, round(cellw), label_h + g.size[1] + 6),
                            self._zone_painter(label_h, g, self.c_digits, "c"), None)

    def _build_zones_column(self) -> None:
        w, h = self.size
        m = 0.03 * h
        x0 = self.cx + self.R + m
        avail = w - x0 - m
        n = len(self.zones)
        blk = min(0.2 * h, (h - 2 * m) / n)
        label_h = max(9, round(blk * 0.22))
        dh = max(8, min(round(blk * 0.45), round(avail * 0.25)))
        g = SegGlyphs(dh, self.glow)
        self.g_zone = g
        y0 = self.cy - n * blk / 2
        for i in range(n):
            self._text_slot(f"z{i}", (round(x0), round(y0 + i * blk), round(avail), label_h + g.size[1] + 4),
                            self._zone_painter(label_h, g, self.c_digits, "c"), None)

    def _lamp_painter(self, hpx: int) -> Callable[[Image.Image, Any], None]:
        def paint(img: Image.Image, key: Any) -> None:
            idx, state = key
            label, colour = self.lamps[idx][0], self.lamps[idx][5]
            w, h = img.size
            if w < 24 or h < 12:
                if state:
                    img.paste(colour, (0, 0, w, h))
                return
            r = max(3, h // 4)
            m = max(3, round(h * 0.14))
            d = ImageDraw.Draw(img)
            dim = CO.scale(colour, 0.28)
            if state:
                # soft glow behind the lit lamp, then the body in the lamp's colour and the label dark on it
                glow = Image.new("L", (w, h), 0)
                ImageDraw.Draw(glow).rounded_rectangle((m, m, w - 1 - m, h - 1 - m), r, fill=255)
                glow = glow.filter(ImageFilter.GaussianBlur(max(2, m * 0.45))).point([int(v * 0.6) for v in range(256)])
                img.paste(colour, (0, 0), glow if self.glow else None)
                d.rounded_rectangle((m, m, w - 1 - m, h - 1 - m), r, fill=colour)
                ink = (10, 10, 10)
            else:
                d.rounded_rectangle((m, m, w - 1 - m, h - 1 - m), r, outline=dim if state is False else CO.scale(colour, 0.15),
                                    width=max(1, h // 22))
                ink = dim if state is False else CO.scale(colour, 0.2)
            fs = _fit(label, w - 2 * m - 2 * r, round((h - 2 * m) * 0.6), True) or 6
            d.text((w // 2, h // 2), label, font=font(fs, True), fill=ink, anchor="mm")
        return paint

    def _build_lamps(self) -> None:
        n = len(self.lamps)
        if not n:
            return
        w, h = self.size
        m = 0.03 * h
        if self.panels:
            x1 = self.cx - self.R - m
            avail = x1 - m
            lh = round(min(0.085 * h, (h - 2 * m) / n - 8))
            lw = round(min(avail, 0.40 * h))
            y0 = self.cy - (n * lh + (n - 1) * 0.3 * lh) / 2
            for i in range(n):
                self._lamp_slot(i, round(x1 - lw), round(y0 + i * 1.3 * lh), lw, lh)
        else:
            lh = max(12, self.strip - 8)
            gap = 0.02 * w
            lw = round(min(0.4 * w / 1.0, (w - gap * (n + 1)) / n))
            tot = n * lw + (n - 1) * gap
            x0 = (w - tot) / 2
            y = h - self.strip + (self.strip - lh) // 2
            for i in range(n):
                self._lamp_slot(i, round(x0 + i * (lw + gap)), y, lw, lh)

    def _lamp_slot(self, i: int, x: int, y: int, w_: int, h_: int) -> None:
        self._text_slot(f"l{i}", (x, y, w_, h_), self._lamp_painter(h_), None)

    # hand mover on the ring (seconds: hand) --------------------------------------------------------------------------------
    def _build_hand_ring(self) -> None:
        R = self.R
        side = math.ceil(2 * R)
        x0, y0 = round(self.cx - R), round(self.cy - R)
        rect = (max(0, x0), max(0, y0), min(self.size[0], x0 + side), min(self.size[1], y0 + side))
        ox, oy = rect[0] - x0, rect[1] - y0
        band = _ellipse_mask(side, side, (R * 0.02, R * 0.02, side - R * 0.02, side - R * 0.02),
                             (R * 0.17, R * 0.17, side - R * 0.17, side - R * 0.17)).crop(
            (ox, oy, ox + rect[2] - rect[0], oy + rect[3] - rect[1]))
        deg_of = lambda k: k * 0.5                                       # noqa: E731

        def paint(img: Image.Image, key: Any) -> None:
            if key is None:
                return
            ang = deg_of(key)
            poly, _ = self._hand_poly(ang)
            mask, mx, my = _poly_mask(tuple(poly), 1 + math.ceil(self._glow_r() * 3), self._glow_r())
            img.paste(self.c_ring, (mx - rect[0], my - rect[1]), mask)

        s = Slot(rect, paint, None, band)
        self.slots["hand"] = s

    def _hand_poly(self, deg: float) -> tuple[list[tuple[float, float]], float]:
        poly, width = self._tick_geom(0, False)
        # a longer, brighter tick at the position: built as a tick rotated to ``deg`` on the ring
        p0, p1 = self._ring_point(deg, 0.86), self._ring_point(deg, 0.975)
        a = math.degrees(math.atan2(p1[0] - p0[0], -(p1[1] - p0[1])))
        length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        mid = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
        return list(rot_rect(mid[0], mid[1], a, -length / 2, length / 2, max(2.0, 0.024 * self.R))), width

    # analog --------------------------------------------------------------------------------------------------------------
    def _build_analog(self) -> None:
        R, cx, cy = self.R, self.cx, self.cy
        st = self._static
        d = ImageDraw.Draw(st)
        # hour bars inside the ring and a fine outline of the dial
        gr = self._glow_r()
        pad = math.ceil(gr * 3) + 1 if self.glow else 1
        side = math.ceil(2 * 0.82 * R)
        x0, y0 = round(cx - 0.82 * R), round(cy - 0.82 * R)
        rect = (max(0, x0), max(0, y0), min(self.size[0], x0 + side), min(self.size[1], y0 + side))
        ox, oy = rect[0] - x0, rect[1] - y0
        disc = _ellipse_mask(side, side, (0, 0, side - 1, side - 1)).crop((ox, oy, ox + rect[2] - rect[0], oy + rect[3] - rect[1]))
        self._an_rect = rect
        ct = self.countdown
        txt_h = round(0.085 * R)
        date_h = round(0.06 * R)

        def paint(img: Image.Image, key: Any) -> None:
            hh, mm, ss, text, datestr, cdtxt, ztxt = key
            dd = ImageDraw.Draw(img)
            ox_, oy_ = rect[0], rect[1]
            if text and R >= 60:
                fs = _fit(text, round(0.6 * R), txt_h, True) or 6
                dd.text((cx - ox_, cy + 0.36 * R - oy_), text, font=font(fs, True), fill=self.c_digits, anchor="mm")
            if datestr and R >= 60:
                fs = _fit(datestr, round(1.0 * R), date_h, True) or 6
                dd.text((cx - ox_, cy + 0.50 * R - oy_), datestr, font=font(fs, True), fill=CO.scale(self.c_digits, 0.62), anchor="mm")
            if ztxt and R >= 60:
                fs = _fit(ztxt, round(1.0 * R), round(date_h * 0.85), True) or 6
                zy = 0.58 if datestr else 0.50
                dd.text((cx - ox_, cy + zy * R - oy_), ztxt, font=font(fs, True), fill=CO.scale(self.c_digits, 0.5), anchor="mm")
            if cdtxt and R >= 60:
                fs = _fit(cdtxt, round(1.0 * R), date_h, True) or 6
                dd.text((cx - ox_, cy - 0.34 * R - oy_), cdtxt, font=font(fs, True), fill=self.c_sdig or self.c_digits, anchor="mm")
            self._draw_hand(img, rect, (hh + mm / 60.0) * 30.0, 0.50, 0.040, self.c_digits)
            self._draw_hand(img, rect, mm * 6.0 + ss / 10.0, 0.76, 0.028, self.c_digits)
            if self.seconds != "off":
                self._draw_hand(img, rect, ss * 6.0, 0.84, 0.010, self.c_ring, tail=0.16, glow=True)
            k = max(2, round(0.026 * R))
            dd.ellipse((cx - ox_ - k, cy - oy_ - k, cx - ox_ + k, cy - oy_ + k), fill=self.c_ring if self.seconds != "off" else self.c_digits)

        s = Slot(rect, paint, None, disc)
        self.slots["analog"] = s
        if self.zones and self.panels:
            self._build_zones_column()
        elif self.zones:
            R_ = self.R
            self._build_zones_row(round(cy + 0.60 * R_), round(0.17 * R_)) if R_ >= 60 else None
        self._build_lamps()

    def _draw_hand(self, img: Image.Image, rect: tuple[int, int, int, int], deg: float, length: float, width: float,
                   colour: RGB, tail: float = 0.0, glow: bool = False) -> None:
        deg = round(deg * 4) / 4.0
        R = self.R
        gr = self._glow_r() * 0.7 if glow else 0.0
        poly = _hand_pts(self.cx, self.cy, deg, length * R, width * R, tail * R)
        mask, x0, y0 = _poly_mask(poly, 1 + math.ceil(gr * 3), gr)
        img.paste(colour, (x0 - rect[0], y0 - rect[1]), mask)

    # chrome: alert border ----------------------------------------------------------------------------------------------------
    def _build_chrome(self) -> None:
        w, h = self.size
        if not self.alerts:
            return
        t = max(2, h // 160)

        def paint(img: Image.Image, key: Any) -> None:
            if key:
                img.paste(key, (0, 0, img.size[0], img.size[1]))

        for nm, rect in (("bt", (0, 0, w, t)), ("bb", (0, h - t, w, h)), ("bl", (0, t, t, h - t)), ("br", (w - t, t, w, h - t))):
            self.slots[nm] = Slot(rect, paint, None)

    # ---- per frame -----------------------------------------------------------------------------------------------------------
    def _set(self, name: str, key: Any) -> None:
        s = self.slots.get(name)
        if s is None or s.key == key:
            return
        patch = s.cache.get(key)
        if patch is None:
            patch = self._static.crop(s.rect)
            s.paint(patch, key)
            if len(s.cache) >= max(2, min(400, 16_000_000 // max(1, patch.size[0] * patch.size[1] * 3))):
                s.cache.clear()                   # a big slot (the dial, the ring's glide) keeps a couple of pictures, not hundreds
            s.cache[key] = patch
        self._canvas.paste(patch, s.rect[:2], s.foot)
        s.key = key
        self._dirty = True

    def _ticks(self, s: int, frac: float) -> None:
        n = LEVELS
        for j in range(60):
            if j < s:
                lv = n
            elif j == s:
                lv = round(n * _smooth(frac / 0.92))
            else:
                lv = 0
            if s == 0 and frac < SWEEP and j > 0:
                p = frac / SWEEP * 63 - 3
                lv = round(n * min(1.0, max(0.0, (j - p) / 3.0)))
            if self.seconds != "ring":
                lv = 0
            if lv != self._tick_levels[j]:
                self._tick_levels[j] = lv
                self._set(f"t{j}", lv)

    def render(self, t: float) -> Image.Image:
        isec = int(t)
        if self._sec_cache is None or self._sec_cache[0] != isec:
            dt = CO.local(t, self.tz)
            hm, ss, ampm = CO.clock_texts(t, self.tz, self.hour_format)
            date = f"{dt.strftime('%a').upper()} {dt.day} {dt.strftime('%b').upper()} {dt.year}"
            ztxt = CO.zone_text(dt) if self.tz_label else ""
            zs = [(lab, CO.clock_texts(t, ztz, self.hour_format)[0].strip().rjust(5)) for lab, ztz in self.zones]
            self._sec_cache = (isec, (dt, hm, ss, ampm, date, ztxt, zs))
        dt, hm, ss, ampm, date, ztxt, zs = self._sec_cache[1]
        s, frac = dt.second, t - math.floor(t)
        self._ticks(s, frac)
        if self.style == "studio":
            for k, ch in enumerate((hm[0], hm[1], hm[3], hm[4])):
                self._set(f"d{k}", ch)
            self._set("colon", round(COLON_STEPS * _breath(frac)))
            if "s0" in self.slots:
                self._set("s0", ss[0])
                self._set("s1", ss[1])
            if "ampm" in self.slots:
                self._set("ampm", ampm)
            if "date" in self.slots:
                self._set("date", date)
            if "tzl" in self.slots:
                self._set("tzl", ztxt)
            if "cd" in self.slots and self.countdown:
                label, left = CO.countdown_remaining(self.countdown, t, self.tz)
                self._set("cd", (label, CO.fmt_countdown(left)))
        else:
            ah = dt.hour % 12
            cd = None
            if self.countdown:
                label, left = CO.countdown_remaining(self.countdown, t, self.tz)
                cd = f"{label} {CO.fmt_countdown(left)}"
            text = hm.strip() + (f" {ampm}" if ampm else "")
            ssq = round((s + frac) * 10) / 10 if self.seconds != "off" else 0
            self._set("analog", (ah, dt.minute, ssq, text, date if self.date else "", cd, ztxt))
        if self.seconds == "hand" and "hand" in self.slots:
            self._set("hand", round((s + frac) * 12))
        for i, z in enumerate(zs):
            if f"z{i}" in self.slots:
                self._set(f"z{i}", z)
        for i in range(len(self.lamps)):
            self._set(f"l{i}", (i, self.lamp_states[i]))
        if self.alerts:
            col = self._border_colour(t)
            dashed = bool(col and self.night and not self.alert[0])
            for nm in ("bt", "bb", "bl", "br"):
                self._set(nm, col)
        else:
            dashed = False
        bkey = (self._banner[:5], int(t) % 2 if self._banner[3] else 0) if self._banner else None
        if self._out is None or self._dirty or bkey != self._out_bkey or self._help != self._out_help \
                or self._hints != self._out_hints:
            self._out = self._canvas.copy()
            if dashed:
                dash_border(ImageDraw.Draw(self._out), self.size, max(2, self.size[1] // 160))
            if bkey is not None:
                self._draw_banner(self._out, bkey[1])
            if self._help:
                self._draw_help(self._out)
            if any(self._hints):
                self._draw_hints(self._out)
            self._out_bkey, self._out_help, self._out_hints = bkey, self._help, self._hints
            self._dirty = False
        return self._out

    def _draw_hints(self, out: Image.Image) -> None:
        """The key bar: keys bright, labels grey, in a black strip across the bottom; the least important hints are
        dropped until the line fits."""
        from ttywall.render.widgets import hint_key_text

        w, h = self.size
        f = font(max(13, min(26, round(h / 40))), False)
        fb = font(f.size, True)
        bh = round(f.size * 1.75) + 6
        items, note, message = self._hints
        gap, chosen = f.size * 2, list(items)
        while True:
            segs: list[tuple[str, str]] = []
            if note:
                segs.append(("n", note))
            if message:
                segs.append(("m", message))
            else:
                for key, label, _r in chosen:
                    segs.append(("k", hint_key_text(key.replace("<^v>", "\u2190\u2191\u2193\u2192"), True)))
                    if label:
                        segs.append(("l", label))
            xs, x = [], 0
            for i, (kind, text) in enumerate(segs):
                if i:
                    x += gap if kind in ("k", "n", "m") or segs[i - 1][0] in ("n", "m") else f.size // 2
                xs.append(x)
                x += round((fb if kind != "l" else f).getlength(text))
            drop = [it for it in chosen if it[2] > 0]
            if x <= w - 2 * f.size or message or not drop:
                break
            chosen.remove(max(drop, key=lambda it: it[2]))
        bt = max(2, h // 160) if self.alerts else 0   # inside the alert border: the frame stays whole while hints show
        d = ImageDraw.Draw(out)
        d.rectangle([bt, h - bh - bt, w - 1 - bt, h - 1 - bt], fill=(0, 0, 0))
        d.line([bt, h - bh - bt, w - 1 - bt, h - bh - bt], fill=(60, 70, 60), width=1)
        ty = h - bh - bt + (bh - f.size) // 2 - 1
        cols = {"k": (255, 255, 255), "l": (150, 170, 150), "n": self.tc["warn"], "m": self.tc["warn"]}
        for (kind, text), sx in zip(segs, xs):
            d.text((f.size + sx, ty), text, font=f if kind == "l" else fb, fill=cols[kind])

    def _draw_help(self, out: Image.Image) -> None:
        """The key list as a framed box in the middle of the picture (a picture has no text layer)."""
        w, h = self.size
        f = font(max(14, min(22, h // 40)), False)
        fb = font(f.size, True)
        rows = self._help or ()
        kw = max([f.getlength(k) for k, _ in rows] + [0]) + f.size * 2
        tw = max([f.getlength(x) for _, x in rows] + [0])
        lh = f.size + 8
        bw, bh = min(w - 16, round(kw + tw) + 48), min(h - 16, lh * (len(rows) + 2) + 16)
        x0, y0 = (w - bw) // 2, (h - bh) // 2
        d = ImageDraw.Draw(out)
        d.rectangle([x0, y0, x0 + bw - 1, y0 + bh - 1], fill=(0, 0, 0), outline=(120, 140, 120), width=2)
        d.text((x0 + 24, y0 + 12), "KEYS", font=fb, fill=self.tc["warn"])
        for i, (k, x) in enumerate(rows):
            y = y0 + 12 + lh * (i + 2)
            if y + lh > y0 + bh:
                break
            d.text((x0 + 24, y), k, font=fb if not x else f, fill=self.tc["warn"])
            d.text((x0 + 24 + kw, y), x, font=f, fill=(200, 215, 200))

    def _draw_banner(self, out: Image.Image, phase: int) -> None:
        """A bar across the top, as on the radar and camera pages: filled, or (flash phase 1) outlined."""
        from ttywall.render.messages import picture_line

        w, h = self.size
        sev = self._banner[0]
        f = font(max(12, min(30, h // 28)), True)
        bh = f.size + 14
        m = max(2, h // 160) + 4
        col = {"crit": self.tc["crit"], "warn": self.tc["warn"]}.get(sev, self.tc["info"])
        line = picture_line(self._banner, lambda s_: f.getlength(s_) <= w - 2 * m - 24)
        d = ImageDraw.Draw(out)
        box = [m, m, w - m - 1, m + bh - 1]
        if phase:
            d.rectangle(box, fill=(0, 0, 0), outline=col, width=3)
            d.text((m + 12, m + 7), line, font=f, fill=col)
        else:
            d.rectangle(box, fill=col)
            d.text((m + 12, m + 7), line, font=f, fill=(0, 0, 0) if sev != "info" or self.night else (255, 255, 255))

    def _border_colour(self, t: float) -> RGB | None:
        crit, warn, muted, unknown = self.alert
        tc = self.tc
        col = tc["crit"] if crit else tc["warn"] if warn else None
        if col is None:
            return None
        if crit and "flash_hi" in tc:                # the theme's own flash colours for a critical border
            if self.flash and not muted and int(t) % 2:
                return tc.get("flash_lo") or (col[0] // 4, col[1] // 4, col[2] // 4)
            return tc["flash_hi"]
        if self.flash and not muted and int(t) % 2:
            return (col[0] // 4, col[1] // 4, col[2] // 4)
        return col


def _hand_pts(cx: float, cy: float, deg: float, length: float, width: float, tail: float) -> tuple[tuple[float, float], ...]:
    a = math.radians(deg)
    ux, uy = math.sin(a), -math.cos(a)
    px, py = -uy, ux
    hw = width / 2
    return ((cx - ux * tail + px * hw, cy - uy * tail + py * hw), (cx + ux * length + px * hw * 0.5, cy + uy * length + py * hw * 0.5),
            (cx + ux * length - px * hw * 0.5, cy + uy * length - py * hw * 0.5), (cx - ux * tail - px * hw, cy - uy * tail - py * hw))
