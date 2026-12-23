"""The ADS-B radar scope as a graphics scene (D26, docs/architecture.md): a PPI display with a rotating beam,
phosphor afterglow, blips that jump once per sweep, steady data blocks, a panel with the flight list.

Input is the ``adsb`` plugin's facts only (``tracks``/``names``/``trails``, east/north km from the receiver). The one
position on the globe the scene may hold is the receiver's, given with ``set_home`` for the optional map (#153): it is
kept in memory, never logged, and used only to draw the map into the static layer.

The picture is a closed form of time (frames can be dropped freely, any picture can be a key picture):

    picture = lighter(static, multiply(D[(beam - theta) mod 1], E)) + steady overlay + flares

* ``theta``: per-pixel bearing, 16 bit (mode I), built once per size.
* ``D``: decay against the angle behind the beam, a 65536-entry table rotated per frame and applied with ``point``.
* ``E``: what reflects (background, rings, radials, optional clutter), gamma-encoded like ``D``.
* each track's last NHITS beam crossings are solved from the track alone (``tau = P * (m + bearing(tau))``), the
  position at ``tau`` dead-reckoned from the latest fix; so a fresh scene and one that rendered other frames give
  the same bytes at the same ``t`` (the one piece of history left is the label slot memory, which only moves labels).
"""
from __future__ import annotations

import logging
import math
import random
import itertools
import time
from array import array
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping

from PIL import Image, ImageChops, ImageDraw

from ttywall.plugins._adsb import (ALT_GROUND, ALT_UNKNOWN, EMERGENCY_SQUAWKS, FT_M, NM_KM, STALE_POSITION_S, Aircraft, decode, dist_unit, fmt_alt,
                                   fmt_dist, fmt_speed, label_data, plain_data, to_dist, trails_of)
from ttywall.render.cells import sanitize
from ttywall.render.gfx.geo import Proj
from ttywall.render.gfx.map import (DEFAULT_TILES, OSM_ATTRIBUTION, RETRY_S, TileCache, TileJob, reach_of,
                                    render_tiles, render_vector)
from ttywall.render.gfx.osmmap import area_for, render_detailed
from ttywall.render.gfx import looks as looks_mod
from ttywall.render.gfx.palette import AMBER, CYAN, RAMP, RED, WHITE, canon_lut
from ttywall.render.gfx.scene import font
from ttywall.render.widgets import hint_key_text

log = logging.getLogger(__name__)

GAMMA = 1.9            # E and D are stored gamma-encoded: multiply() of the two is the encoded product
FLOOR = 150            # a blip never fades below this ramp index (about 63 %): targets are never invisible, and always
                       # well above the map (MAP_TOP)
NHITS = 5              # blip + 4 older hits
ICON = 235             # aircraft icon level when there is no sweep to light it
MAP_TOP = 60           # the map's brightest feature (a runway or coast at full brightness) in ramp levels: the map is
MAP_SRC = 160          # the dimmest layer; the map renderers' own levels (up to about MAP_SRC) are scaled to it
HALO = 2              # dark halo behind data-block text, in pixels
HIST_DOTS = 6          # history dots behind an aircraft (the source's trail, newest first, evenly picked)
HIST_LEVELS = (190, 70)  # ... newest .. oldest level
VECTOR_MIN = 1.0       # speed vector: minutes of travel it shows
VECTOR_MAX = 0.35      # ... at most this fraction of the scope radius (a zoomed-in view: no lines across the scope)
COAST_SWEEPS = 3       # a track without a fresh position coasts this many sweeps, then it is dropped
COAST_CEIL = 0.6       # ... drawn at most this bright, without a flash
SLOW_SWEEP = 3.0       # sweep period factor while the source has no data
DEFAULT_RANGE_KM = 80 * NM_KM
TILE_SETTLE_S = 1.0    # a zoomed or panned view must stay this long before its map tiles are asked for
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
DIRS = ((1, -1), (1, 0), (1, 1), (-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1))
LEADS = (20, 38)
FOLLOW_SLACK = 0.02    # a followed aircraft may drift this fraction of the range off the centre before the view moves
TRAIL_SEL = (95, 200)  # the selected flight's history line: oldest .. newest, well above the others
PANEL_MIN_W, PANEL_MIN_H, LIST_MIN_H = 420, 300, 720
SQ_LIST_MIN_H = 400         # the narrow panel keeps its list down to this height (720p with a key bar, 800x480)


def atc_data(a: Aircraft, units: str) -> str:
    """Line 2 of an ATC block: level in hundreds, trend arrow (a space when level) and speed in tens: ``340↓45``,
    ``GND``, ``---`` for an unknown level."""
    if a.alt == ALT_GROUND:
        alt = "GND"
    elif a.alt == ALT_UNKNOWN:
        alt = "---"
    else:
        alt = f"{round(max(0, a.alt if units == 'aviation' else a.alt * FT_M) / 100):03d}"
    spd = "--" if a.gs < 0 else f"{round((a.gs if units == 'aviation' else a.gs * NM_KM) / 10):02d}"
    arrow = " " if a.alt == ALT_GROUND or a.ground else "\u2191" if a.vs > 250 else "\u2193" if a.vs < -250 else " "
    return f"{alt}{arrow}{spd}"


def tracker_data(a: Aircraft, units: str) -> str:
    """Line 2 of a tracker block: ``FL350\u2191 480kt`` (feet to the nearest 100 below the transition altitude,
    metres to the nearest 100 in metric units: ``9800m 890km/h``)."""
    aviation = units == "aviation"
    if a.alt == ALT_GROUND:
        alt = "GND"
    elif a.alt == ALT_UNKNOWN:
        alt = ""
    elif aviation and a.alt >= 18000:
        alt = f"FL{a.alt // 100:03d}"
    else:
        alt = str(round((a.alt if aviation else a.alt * FT_M) / 100) * 100) + ("" if aviation else "m")
    arrow = "" if a.alt == ALT_GROUND or a.ground else "\u2191" if a.vs > 250 else "\u2193" if a.vs < -250 else ""
    spd = "" if a.gs < 0 else f"{fmt_speed(a.gs, units)}{'kt' if aviation else 'km/h'}"
    return (f"{alt}{arrow} {spd}").strip()


@lru_cache(maxsize=4)
def _theta(W: int, H: int | None = None) -> Image.Image:
    """Bearing of every pixel of a W x H scope (square when H is left out), 16 bit, about the centre (W//2, H//2)."""
    H = W if H is None else H
    cx, cy = W // 2, H // 2
    k = 65536 / (2 * math.pi)
    at = math.atan2
    buf = array("i", bytes(4 * W * H))
    i = 0
    for y in range(H):
        dy = cy - y
        for x in range(W):
            buf[i] = int(at(x - cx, dy) * k) & 65535
            i += 1
    return Image.frombytes("I", (W, H), buf.tobytes())


@lru_cache(maxsize=8)
def decay_table(tail: float = 2.4, flash: float = 0.42, fast: float = 26.0, lead_deg: float = 0.35) -> bytes:
    """D(p), p = fraction of a revolution behind the beam, as 65536 bytes: a bright flash that drops within about
    10 degrees and a long tail, with a soft leading edge (anti-aliasing in front of the beam)."""
    out = bytearray(65536)
    lead = lead_deg / 360.0
    for i in range(65536):
        p = i / 65536.0
        if p > 1 - lead:
            d = (p - (1 - lead)) / lead
        else:
            d = flash * math.exp(-p * 360 / fast * 4.0) + (1 - flash) * math.exp(-p * tail)
        out[i] = min(255, round(255 * d ** (1 / GAMMA)))
    return bytes(out)


@dataclass(frozen=True)
class Layout:
    S: int                  # scope square
    m: int                  # safe margin
    panel: str              # "right" | "below" | "none"
    ox: int                 # x of the scope in the picture
    box: tuple[int, int, int, int] | None   # panel x, y, w, h
    show_list: bool
    scope: str = "round"    # "round" | "square" (the scope fills the area left of a narrow panel)
    SW: int = 0             # scope picture size (round: S x S)
    SH: int = 0


def ring_text(v: float) -> str:
    """A ring distance: a quarter of a zoom step stays exact (12.5, 6.25), anything else is rounded."""
    if v < 100 and abs(v * 4 - round(v * 4)) < 0.02:
        return f"{round(v, 2):g}"
    return f"{v:.0f}" if v >= 10 or abs(v - round(v)) < 0.05 else f"{v:.1f}"


def panel_width(w: int) -> int:
    """Width of the narrow flight panel of a square scope: 263 px at 1920, 206 at 1280 (and below)."""
    return max(206, round(w * 0.137))


def plan_layout(w: int, h: int, bar_h: int = 0, scope: str = "square") -> Layout:
    """``scope="square"``: the scope is a rectangle filling the picture left of a narrow panel (``panel_width``, full
    height; under 640 px of width there is no panel and the scope is the whole picture). ``"round"``: panel to the right if the width left of the scope square is at least 420 px, else below the scope if the
    height left is at least 300 px, else no panel and the scope centred (4:3 at 1024x768). Under 720 px of height
    (400 for the narrow panel) the track list is dropped. ``bar_h``: a strip at the bottom of the picture for the key
    bar, outside everything planned here."""
    h -= bar_h
    S = min(w, h)
    m = int(0.03 * S)
    if scope == "square":
        if w >= 640:
            pw = panel_width(w)
            return Layout(S, m, "right", 0, (w - pw, 0, pw, h), h >= SQ_LIST_MIN_H, "square", w - pw, h)
        return Layout(S, m, "none", 0, None, False, "square", w, h)
    if w - S >= PANEL_MIN_W:
        return Layout(S, m, "right", 0, (S, m, w - S - m, h - 2 * m), h >= LIST_MIN_H, "round", S, S)
    if h - S >= PANEL_MIN_H:
        return Layout(S, m, "below", (w - S) // 2, (m, S, w - 2 * m, h - S - m), True, "round", S, S)
    return Layout(S, m, "none", (w - S) // 2, None, False, "round", S, S)


def _clip_rect(ax: float, ay: float, bx: float, by: float, x0: float, y0: float,
               x1: float, y1: float) -> tuple[float, float, float, float] | None:
    """The part of segment a-b inside the rectangle (Liang-Barsky), or None."""
    dx, dy = bx - ax, by - ay
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            if r > t1:
                return None
            t0 = max(t0, r)
        else:
            if r < t0:
                return None
            t1 = min(t1, r)
    if t0 >= t1:
        return None
    return ax + dx * t0, ay + dy * t0, ax + dx * t1, ay + dy * t1


def _clip_circle(ax: float, ay: float, bx: float, by: float, cx: float, cy: float,
                 r: float) -> tuple[float, float, float, float] | None:
    """The part of segment a-b inside the circle (cx, cy, r), or None."""
    dx, dy = bx - ax, by - ay
    fx, fy = ax - cx, ay - cy
    qa = dx * dx + dy * dy
    qb = 2 * (fx * dx + fy * dy)
    qc = fx * fx + fy * fy - r * r
    disc = qb * qb - 4 * qa * qc
    if qa == 0 or disc <= 0:                 # a point, or a line that misses the circle
        return None
    sq = math.sqrt(disc)
    t0, t1 = max(0.0, (-qb - sq) / (2 * qa)), min(1.0, (-qb + sq) / (2 * qa))
    if t0 >= t1:
        return None
    return ax + dx * t0, ay + dy * t0, ax + dx * t1, ay + dy * t1


class Track:
    """One aircraft as of its latest fix; positions at other times are dead-reckoned from it."""
    __slots__ = ("ac", "t_fix", "key", "slot", "trail", "hit_cache", "hold")

    def __init__(self, ac: Aircraft, t_fix: float, key: str, slot: tuple[int, int, int] | None = None,
                 trail: list[tuple[float, float]] | None = None, hold: float = STALE_POSITION_S) -> None:
        self.ac, self.t_fix, self.key, self.slot = ac, t_fix, key, slot
        self.hold = hold  # seconds a fix counts as current (longer for a source that polls slowly)
        self.trail = trail or []  # the source's past positions (east, north km), oldest first
        # beam crossings already solved: (view_de, view_dn, period) and {m: (tau, e, n)} (a new fix is a new Track)
        self.hit_cache: tuple[tuple[float, float, float], dict[int, tuple[float, float, float]]] | None = None

    def pos(self, tau: float) -> tuple[float, float]:
        a = self.ac
        if a.gs < 0 or a.track < 0 or a.ground:
            return a.e, a.n
        d = a.gs * NM_KM / 3600.0 * (tau - self.t_fix)
        b = math.radians(a.track)
        return a.e + d * math.sin(b), a.n + d * math.cos(b)

    def coasting(self, t: float) -> bool:
        return self.ac.stale or t - self.t_fix > self.hold


def _hit(a: tuple, b: tuple, gx: float = 0, gy: float = 0) -> bool:
    return a[0] < b[2] + gx and b[0] < a[2] + gx and a[1] < b[3] + gy and b[1] < a[3] + gy


class RadarScene:
    night = False           # the red night look (#799)
    def __init__(self, w: int = 1920, h: int = 1080, *, period: float = 10.0, range_km: float | None = None,
                 kind: str = "p7", fmt: str | None = "rgb565", clutter: bool = False, seed: int = 7, tail: float = 2.4,
                 bg: int = 40, dither: bool = True, label_scale: float = 1.0, fast_deg: float = 20.0,
                 labels: bool = True, max_labels: int = 30, hide_ground: bool = False,
                 data: str | None = None, icon: str = "plane", look: str = "atc", colour_by: str | None = None, map: str = "none", map_style: str = "phosphor",
                 map_tiles: str | None = None, map_attribution: str | None = None, map_airports: bool = True,
                 map_brightness: float = 0.7, tile_cache: str | None = None, sweep: bool = True,
                 map_detail: str = "normal", map_labels: bool = True, map_refresh_days: float = 30,
                 overpass_url: str | None = None, map_file: str | None = None, osm_cache: str | None = None,
                 list_size: str = "small", keybar: bool = False, scope: str = "square", tc: tuple = ()) -> None:
        if w < 64 or h < 64:
            raise ValueError("picture too small")
        self.size = (w, h)
        self.w, self.h = w, h
        self.period = float(period)
        self.range_opt = range_km
        self.kind = kind
        self.look = looks_mod.get(look if look in looks_mod.LOOKS else "atc").name
        lk = self.lk = looks_mod.get(self.look)
        self.modern = lk.flat
        self.pal = looks_mod.themed(looks_mod.palette(lk, kind), tc)    # accents from the display's theme (#404)
        self.fast_deg = fast_deg
        self.bg = bg
        self.labels_on, self.max_labels, self.hide_ground = labels, max_labels, hide_ground
        # line 2 of a data block: plain "4,475 ft ↑ 243 kt"; atc "340↓45 A320" (level in hundreds, trend, speed in tens;
        # on phosphor the old "044^24"); tracker "FL350↑ 480kt". No ``data`` option: the look's own.
        ds_ = data if data in ("plain", "atc") else lk.data
        self.data_style = "atc_old" if ds_ == "atc" and not lk.flat else ds_
        # altitude colours: the tracker look's default; optional on atc; not on phosphor (no band colours in its palette)
        self.bands = lk.flat and (colour_by == "altitude" or (colour_by is None and lk.colour_by == "altitude"))
        self.icon = "dot" if icon == "dot" else "plane"
        k0 = max(0.85, min(w, h) / 1080) * label_scale
        self.f_bar = font(max(11, round(20 * k0)))
        self.bar_h = round(self.f_bar.size * 1.75) + 8 if keybar else 0   # the key bar's strip (set_hints)
        self.sweep_opt = bool(sweep) and not lk.flat             # the sweep exists only in the phosphor look
        self.list_small = list_size != "normal"
        self.scope = "round" if scope == "round" else "square"
        self.layout = lay = plan_layout(w, h, self.bar_h, self.scope)
        S, self.m, self.ox = lay.S, lay.m, lay.ox
        self.S = S
        self.SW, self.SH = lay.SW, lay.SH                            # the scope picture (round: S x S)
        self.square = lay.scope == "square"
        k = self.k = max(0.85, S / 1080) * label_scale
        sz = lambda v: max(11, round(v * k))                         # noqa: E731
        self.f_ring, self.f_cs, self.f_l2 = font(sz(14)), font(sz(17), True), font(sz(15))
        self.f_hdr, self.f_list, self.f_small, self.f_cmp = font(sz(26), True), font(sz(20)), font(sz(15)), font(sz(24), True)
        self.f_row = font(sz(16 if self.list_small else 20))             # the flight list's rows
        self.row_pad = 3 if self.list_small else 6
        self.D = decay_table(tail)
        self._r2: bytes | None = None
        self._r2_of: Any = None
        self.canon = canon_lut(self.pal, fmt)
        amber_tint = kind == "amber" and not lk.flat
        self.emc = RED if not amber_tint else CYAN            # emergency accent: must differ from the theme colour
        self.hl = CYAN if lk.hl == "cyan" else AMBER           # header highlight (clock, key bar)
        self.sel_acc = {"cyan": CYAN, "white": WHITE}.get(lk.sel, self.emc if amber_tint else AMBER)   # the selected flight
        self.watch_acc = WHITE if amber_tint else AMBER        # watch-list aircraft (emergency and selection win)
        self.sq_h = 7                                          # atc symbol: half the square (set with R below)
        self.key_box: tuple | None = None                      # where the altitude colour key is on a square scope
        self.cx, self.cy = self.SW // 2, self.SH // 2
        if self.square:                                        # the range ring touches the top and bottom, almost
            self.R = max(20, S // 2 - round(20 * k))
            kp = min(w, h - self.bar_h) / 1080                  # the narrow panel's type: 14 px at 1080, 11 at 720
            self.pf_h = font(max(13, round(19 * kp)), True)
            self.pf_s = font(max(10, round(12 * kp)))
            self.pf_r = font(max(11, round(14 * kp)))
            self.pf_c = font(max(9, round(10 * kp)))
        else:
            self.R = max(20, S // 2 - self.m - round(46 * k))  # margins for overscan and the compass rose
        c = self.canon
        rn = lk.ramp_n
        self.ci = (lambda i: c[int(i)]) if c else int                  # palette index -> the one that shows for it   # noqa: E731
        self.cv = (lambda v: c[lk.scale(v)]) if c else lk.scale        # level 0..239 -> palette index   # noqa: E731
        self.clamp_lut = [self.ci(min(v, rn - 1)) for v in range(256)]
        self.fold_lut = [self.ci(v) if v < rn else v for v in range(256)]
        self.dim_lut = [self.ci(int(v * 0.45)) if v < rn else v for v in range(256)]
        self.sq_h = max(5, round(self.R / 75))
        # levels of the static drawing (rings, ticks, labels); the flat looks keep the rings and ticks dimmer
        self.q = dict(ring=46, ring_out=74, ring_txt=84, radial=30, tick=120, tick_minor=78, cmp=170, cmp_minor=112,
                      cross=120, attr=100)
        if lk.flat:
            self.q.update(ring=22, ring_out=34, ring_txt=86, radial=16, tick=84, tick_minor=56, cmp=125, cmp_minor=95,
                          cross=100, attr=90)
        self.map_clamp = [lk.scale(min(MAP_TOP, round(MAP_TOP * (v / MAP_SRC) ** 0.5))) if v else 0 for v in range(256)]   # the map stays under the traffic
        # map (issue #153): ``map_style: color`` falls back to phosphor until the true-colour picture encoding exists
        self.map_mode = map if map in ("vector", "tiles", "detailed") else "none"
        self.osm_opts = dict(url=overpass_url, detail=map_detail if map_detail in ("low", "normal", "high") else "normal",
                             file=map_file, cache_dir=osm_cache, refresh_days=map_refresh_days)
        self.map_labels = bool(map_labels)
        self._osm_on = False
        self.map_style = "phosphor"
        self.map_airports = bool(map_airports)
        self.map_brightness = max(0.0, min(1.0, float(map_brightness)))
        self.map_tiles, self.map_attribution, self.tile_cache = map_tiles, map_attribution, tile_cache
        self._home: tuple[float, float] | None = None      # receiver position: memory only, never logged or published
        self._tc = None
        self._warned: set[str] = set()
        self._jobs: dict[tuple, Any] = {}
        self._tile_want: tuple[tuple, float] | None = None  # (view key, since): the tiles job waits for it to settle
        self._map_img: tuple[tuple, Any] | None = None
        self._stand: tuple[tuple, Any] | None = None   # _stand_in's last picture
        self._map_gen = 0
        self.map_drawn = False
        self.dither_img = None
        if dither:
            row = [bytes((BAYER[y][x % 4] * 4) // 16 for x in range(self.SW)) for y in range(4)]
            self.dither_img = Image.frombytes("L", (self.SW, self.SH), b"".join(row[y % 4] for y in range(self.SH)))
        self._theta_img: Image.Image | None = None
        self._theta8_img: Image.Image | None = None
        self.cheap_fade = False      # #174: 256 fade levels per revolution instead of 65536 (set by the pump while short of CPU)
        self.rng = random.Random(seed)
        self.clutter = clutter
        # data
        self.units = "aviation"
        self.tracks: list[Track] = []
        self.hold_s = STALE_POSITION_S      # how long a fix is current (facts period_s)
        self.via = ""                       # attribution of a public feed (facts via)
        self.facts: Mapping[str, Any] = {}
        self.no_data_since: float | None = None
        self._gen = 0
        self.alert: tuple[int, int, bool, int] = (0, 0, False, 0)   # crit, warn, muted, unknown (unacknowledged)
        self.flash = True                                    # the border alternates (else it is steady)
        # caches
        self._static_key: tuple | None = None
        self._sig: tuple | None = None
        self.fixed: Image.Image | None = None
        self.labels: list[tuple[str, int, tuple[float, float, float, float]]] = []   # key, lines, box (for tests)
        self._shown: list[tuple[Track, list[tuple[float, float, float]]]] = []
        self._panel_key: tuple | None = None
        self._panel: Image.Image | None = None
        self._slow: tuple[float, float] | None = None       # (stale since, beam fraction then)
        self._hints: tuple = ((), "", "")                    # key hints, state note, last answer (set_hints)
        self._hint_img: tuple | None = None                  # (key, image, x, y) of the drawn strip
        self._help: tuple | None = None                      # key help rows drawn over the picture (set_help)
        self._help_img: tuple | None = None
        self._banner: tuple = ()                             # the message banner (set_banner), docs/messages.md
        self._banner_img: tuple | None = None
        self.view_range: float | None = None                 # the display's view (set_view): range, centre, sweep
        self.view_de = self.view_dn = 0.0
        self.view_sweep: bool | None = None
        self._steady: tuple[tuple, Image.Image] | None = None
        self.sel = ""                                        # the selected flight's hex (set_view); follow: it is the centre
        self.follow = False
        self.focus = ""                                      # radar control's focus (set_view): "map" | "list" | ""
        self.list_rows = 0                                   # rows the flight list shows (a PgUp/PgDn step)
        self._listed: list[str] | None = None                # hex of the rows drawn in the list; None: no list
        self._primed = False
        self._list_off = 0                                   # first listed row while a selection scrolls the list
        self._last_t: float | None = None
        self._mask_cache: dict[tuple, tuple] = {}

    @property
    def theta(self) -> Image.Image:
        """Bearing of every scope pixel; built on first use (only a sweeping scope needs it)."""
        if self._theta_img is None:
            self._theta_img = _theta(self.SW, self.SH)
        return self._theta_img

    # ---- inputs --------------------------------------------------------------------------------------------------
    @property
    def theta8(self) -> Image.Image:
        """The bearing of every pixel in 256 steps (about 1.4 degrees), 8 bit: the cheap afterglow maps it with a 256 table."""
        if self._theta8_img is None:
            self._theta8_img = self.theta.point([i >> 8 for i in range(65536)], "L")
        return self._theta8_img

    def palette(self) -> bytes:
        return self.pal

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        """The header counts of every page. ``flash``: the flash policy wants a flashing signal now (a problem that
        flashes, not muted, not acknowledged, flashing not switched off for the display); else the border is steady."""
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items=(), note: str = "", message: str = "") -> None:
        """The keyboard hints of the display (same items as the text footer, docs/INTERFACES.md 16): ``(key, label,
        rank)`` in display order, the state ``note`` (PAUSED, HOLD m:ss) and the answer to the last key. Drawn at the
        bottom right, outside the scope circle."""
        self._hints = (tuple(items), str(note), str(message))

    def set_banner(self, banner: tuple = ()) -> None:
        """The message board's banner of this display: ``(severity, title, text, flash, more, id)`` or ``()``. Drawn
        across the top of the picture, over the scope's rim like the alert border."""
        self._banner = tuple(banner) if banner else ()

    def set_help(self, rows=None) -> None:
        """Key help rows ``(keys, what)`` to draw over the picture, or None."""
        self._help = tuple(rows) if rows else None

    def set_view(self, range_km: float | None = None, de: float = 0.0, dn: float = 0.0,
                 sweep: bool | None = None, sel: str = "", follow: bool = False, focus: str = "") -> None:
        """The attached display's view (docs/INTERFACES.md 16): a range other than the page's, the centre of the
        scope ``de`` / ``dn`` km east / north of the receiver, a sweep choice, the selected flight (its hex) and
        whether the view follows it. While following, the scene moves the centre itself (``de`` / ``dn`` are only the
        start). ``focus``: "map" | "list" in radar control (a thin frame shows it), "" outside it. Never saved; the
        static layer, the map and the blips follow."""
        focus = focus if focus in ("map", "list") else ""
        if focus != self.focus:
            self.focus, self._steady = focus, None
        rk = float(range_km) if range_km else None
        follow = bool(follow and sel)
        if follow and self.follow:
            de, dn = self.view_de, self.view_dn
        if (rk, de, dn, sweep) != (self.view_range, self.view_de, self.view_dn, self.view_sweep):
            self.view_range, self.view_de, self.view_dn, self.view_sweep = rk, float(de), float(dn), sweep
            self._sig = None
        if (sel, follow) != (self.sel, self.follow):
            if follow and not self.follow:
                self._primed = False
            if not sel:
                self._list_off = 0
            self.sel, self.follow = sel, follow
            self._sig = None
            self._steady = None

    @property
    def sweeping(self) -> bool:
        if self.modern:                                  # the beam and afterglow exist only in the phosphor look
            return False
        return self.sweep_opt if self.view_sweep is None else self.view_sweep

    def _coast_s(self, sweep_s: float) -> float:
        """Seconds after its fix that an aircraft is dropped from the scope."""
        slow = self.hold_s + sweep_s if self.hold_s > STALE_POSITION_S else 0.0
        return max(COAST_SWEEPS * sweep_s, slow)

    def update(self, facts: Mapping[str, Any], at: float) -> None:
        """New ``adsb`` facts received at ``at`` (epoch s). Aircraft are keyed by hex; a fix is dated ``at - age``."""
        self.facts = facts
        self.units = "metric" if facts.get("units") == "metric" else "aviation"
        old = {tr.key: tr.slot for tr in self.tracks}
        trails = trails_of(facts)
        every = facts.get("period_s")   # a public feed: one fix per poll, 10 to 180 s apart
        self.hold_s = max(STALE_POSITION_S, 1.5 * every) if isinstance(every, (int, float)) else STALE_POSITION_S
        via = sanitize(str(facts.get("via") or ""))[:40]
        if via != self.via:
            self.via, self._static_key = via, None
        out = []
        for ac in decode(facts):
            if not ac.has_pos or (self.hide_ground and ac.ground):
                continue
            key = ac.hex or f"#{ac.index}"
            out.append(Track(ac, at - max(0.0, ac.age), key, old.get(key), trails.get(ac.index), self.hold_s))
        self.tracks = out
        self.no_data_since = None
        self._slow = None
        self._gen += 1

    def set_home(self, home: tuple[float, float] | None) -> None:
        """Receiver position (degrees, a pair) for the map; None = unknown (no map is drawn). Held in memory only."""
        if home != self._home:
            self._home = home
            self._static_key = None

    def set_no_data(self, since: float | None) -> None:
        """The source is stale or failed: dimmed scope, no blips, "NO DATA since", slow sweep. None = data again."""
        if since is None:
            self.no_data_since = None
            self._slow = None
        elif self.no_data_since is None:
            self.no_data_since = since
            self._slow = (since, (since / self.period) % 1.0)
        self._gen += 1

    @property
    def range_km(self) -> float:
        return self.view_range or self.base_range_km

    @property
    def base_range_km(self) -> float:
        """The range of the page (option, else the source's automatic range), before any zoom."""
        if self.range_opt:
            return float(self.range_opt)
        r = self.facts.get("range_auto_km")
        return float(r) if isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0 else DEFAULT_RANGE_KM

    def _phase(self, t: float) -> float:
        if self._slow:
            ts, a0 = self._slow
            return (a0 + max(0.0, t - ts) / (self.period * SLOW_SWEEP)) % 1.0
        return (t / self.period) % 1.0

    # ---- geometry ------------------------------------------------------------------------------------------------
    def _xy(self, brg_deg: float, r_px: float) -> tuple[float, float]:
        a = math.radians(brg_deg)
        return self.cx + r_px * math.sin(a), self.cy - r_px * math.cos(a)

    def _px(self, e: float, n: float) -> tuple[float, float]:
        k = self.R / self.range_km
        return self.cx + (e - self.view_de) * k, self.cy - (n - self.view_dn) * k

    def _visible(self, e: float, n: float) -> bool:
        if self.square:
            x, y = self._px(e, n)
            return 6 <= x <= self.SW - 6 and 6 <= y <= self.SH - 6
        return math.hypot(e - self.view_de, n - self.view_dn) < self.range_km * 0.97

    def _clip(self, ax: float, ay: float, bx: float, by: float) -> tuple[float, float, float, float] | None:
        """The part of a line inside the scope: its circle, or its rectangle."""
        if self.square:
            return _clip_rect(ax, ay, bx, by, 3, 3, self.SW - 3, self.SH - 3)
        return _clip_circle(ax, ay, bx, by, self.cx, self.cy, self.R * 0.97)

    def _edge_pt(self, brg: float, inset: float = 0.0) -> tuple[float, float, float, float]:
        """Where the ray from the centre at bearing ``brg`` leaves the scope rectangle (shrunk by ``inset``):
        (x, y, inward normal x, inward normal y)."""
        a = math.radians(brg)
        dx, dy = math.sin(a), -math.cos(a)
        hw, hh = self.SW / 2 - inset, self.SH / 2 - inset
        tx = hw / abs(dx) if abs(dx) > 1e-9 else math.inf
        ty = hh / abs(dy) if abs(dy) > 1e-9 else math.inf
        if tx < ty:
            return self.cx + dx * tx, self.cy + dy * tx, -math.copysign(1, dx), 0.0
        return self.cx + dx * ty, self.cy + dy * ty, 0.0, -math.copysign(1, dy)

    def _ordered(self, shown: list) -> list:
        """The flight list's order: emergencies first, then nearest to the receiver."""
        return sorted(shown, key=lambda b: (not b[0].ac.emergency, math.hypot(b[1][0][1], b[1][0][2])))

    def flight_order(self) -> list[tuple[str, str]]:
        """(hex, callsign) of the flights of the last picture in the order of the list."""
        return [(tr.key, sanitize(tr.ac.callsign)) for tr, _ in self._ordered(self._shown)]

    def list_order(self) -> list[tuple[str, str]]:
        """(hex, callsign) of the rows of the flight list as drawn (it may be scrolled, pinned emergencies first);
        every flight of the last picture, in the list's order, where no list is drawn."""
        order = self.flight_order()
        if self._listed is None:
            return order
        names = dict(order)
        return [(k, names[k]) for k in self._listed if k in names]

    def track_state(self, key: str) -> tuple[bool, str | None]:
        """(has data, callsign or None when the flight is not there): lets the keyboard notice a lost flight."""
        ready = bool(self.facts)
        for tr in self.tracks:
            if tr.key == key and not (self._last_t is not None and self._last_t - tr.t_fix > self._coast_s(self.period)):
                return ready, sanitize(tr.ac.callsign)
        return ready, None

    def _follow_step(self, t: float) -> None:
        """Following: the centre moves onto the aircraft (dead-reckoned to ``t``; the latest report with the sweep off)
        once it drifted a little off it, so the static layer and the map tiles are not rebuilt every frame."""
        if not (self.follow and self.sel) or self.no_data_since is not None:
            return
        tr = next((x for x in self.tracks if x.key == self.sel), None)
        if tr is None:
            return
        e, n = tr.pos(t) if self.sweeping else (tr.ac.e, tr.ac.n)
        if not self._primed or math.hypot(e - self.view_de, n - self.view_dn) > self.range_km * FOLLOW_SLACK:
            self.view_de, self.view_dn = e, n
            self._primed = True

    def _view_key(self) -> tuple:
        return (round(self.range_km, 3), round(self.view_de, 3), round(self.view_dn, 3))

    def sel_callsign(self) -> str:
        tr = next((x for x in self.tracks if x.key == self.sel), None)
        return (sanitize(tr.ac.callsign) if tr else "") or self.sel

    def view_text(self) -> str:
        """``centred`` or ``offset 12 km NE``, in the units of the page."""
        if self.follow:
            return f"following {self.sel_callsign()}"
        d = math.hypot(self.view_de, self.view_dn)
        if d < 0.05:
            return "centred"
        pts = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
        brg = math.degrees(math.atan2(self.view_de, self.view_dn)) % 360
        return f"offset {to_dist(d, self.units):.0f} {dist_unit(self.units).upper()} {pts[int((brg + 22.5) // 45) % 8]}"

    # ---- static layers: once per size and range ---------------------------------------------------------------------
    def _ensure_static(self) -> None:
        mp = self._map_layer()
        key = (self._view_key(), self.units, self._home, self._map_gen if mp is not None else None)
        if key == self._static_key:
            return
        self._static_key = key
        self._sig = None
        S, cx, cy, R = self.S, self.cx, self.cy, self.R
        lv, Q = self.lk.scale, self.q
        SW, SH, sq = self.SW, self.SH, self.square
        st = Image.new("L", (SW, SH), 0)        # always visible (ramp index)
        ex = Image.new("L", (SW, SH), 0)        # reflectivity (encoded, 0..255)
        ds, de = ImageDraw.Draw(st), ImageDraw.Draw(ex)
        rng = random.Random(7)
        rx, ry = self._px(0.0, 0.0)             # the receiver (the scope's centre unless panned)
        self.obst_static: list[tuple] = [(rx - 9, ry - 9, rx + 9, ry + 9)]
        if sq:
            de.rectangle((0, 0, SW, SH), fill=self.bg)
        else:
            de.ellipse((cx - R, cy - R, cx + R, cy + R), fill=self.bg)
        if mp is not None:                       # added to the background (a dim map must not vanish under it)
            st = ImageChops.add(st, mp).point(self.map_clamp)
            ds = ImageDraw.Draw(st)
        if self.clutter:                         # ground clutter near the centre + a few weather cells
            for _ in range(2600):
                r = abs(rng.gauss(0, R * 0.11)) + 4
                x, y = self._xy(rng.random() * 360, r)
                de.point((x, y), fill=rng.randrange(80, 170))
            for _ in range(5):
                bx, by = self._xy(rng.random() * 360, R * (0.35 + 0.5 * rng.random()))
                for _ in range(500):
                    x, y = bx + rng.gauss(0, R * 0.035), by + rng.gauss(0, R * 0.02)
                    if (x - cx) ** 2 + (y - cy) ** 2 < R * R:
                        de.point((x, y), fill=rng.randrange(70, 110))
        rings = 4
        disp = to_dist(self.range_km, self.units)
        n_rings = rings
        if sq:                                   # the rings go on to the corners (the picture clips them)
            n_rings = max(rings, int(math.hypot(SW / 2, SH / 2) / R * rings) + 1)
        for i in range(1, n_rings + 1):
            r = R * i / rings
            ds.ellipse((cx - r, cy - r, cx + r, cy + r), outline=lv(Q['ring']) if i != rings else lv(Q['ring_out']), width=1 if i != rings else 2)
            de.ellipse((cx - r, cy - r, cx + r, cy + r), outline=110, width=1)
            if i != rings:
                txt = ring_text(disp * i / rings)
                if r <= cy - 14 * self.k:        # on the north axis; further out (a wide scope) on the east axis
                    xy, anchor = (cx + 5, cy - r + 3), "la"
                elif sq and r <= SW - cx - 12 * self.k:
                    xy, anchor = (cx + r - 5, cy + 4), "ra"
                else:
                    continue
                ds.text(xy, txt, font=self.f_ring, fill=lv(Q['ring_txt']), anchor=anchor)
                bb = ds.textbbox(xy, txt, font=self.f_ring, anchor=anchor)
                self.obst_static.append((bb[0] - 3, bb[1] - 3, bb[2] + 3, bb[3] + 3))
        far = math.hypot(SW, SH) if sq else R
        for b in range(0, 360, 30):              # faint radials
            ds.line((*self._xy(b, R * 0.06), *self._xy(b, far)), fill=lv(Q['radial']))
            de.line((*self._xy(b, R * 0.06), *self._xy(b, far)), fill=80)
        if sq:
            self._edge_marks(ds)
        else:
            for b in range(0, 360, 5):           # bearing ticks outside the rim
                ln = 14 if b % 30 == 0 else 9 if b % 10 == 0 else 5
                ds.line((*self._xy(b, R + 2), *self._xy(b, R + 2 + ln)), fill=lv(Q['tick'] if b % 10 == 0 else Q['tick_minor']))
            for b in range(0, 360, 30):
                txt = {0: "N", 90: "E", 180: "S", 270: "W"}.get(b, f"{b:03d}")
                f = self.f_cmp if b % 90 == 0 else self.f_ring
                x, y = self._xy(b, R + 30 * self.k)
                ds.text((x, y), txt, font=f, fill=lv(Q['cmp'] if b % 90 == 0 else Q['cmp_minor']), anchor="mm")
        if (0 <= rx <= SW and 0 <= ry <= SH) if sq else math.hypot(rx - cx, ry - cy) < R:
            ds.line((rx - 7, ry, rx + 7, ry), fill=lv(Q['cross']))
            ds.line((rx, ry - 7, rx, ry + 7), fill=lv(Q['cross']))
        self.map_drawn = mp is not None
        att = self._attribution() if mp is not None and not (sq and self.layout.box) else None   # else the panel
        if att:
            xy = (self.m, SH - self.m - round(18 * self.k)) if sq else (self.m, S - self.m - round(18 * self.k))
            ds.text(xy, att, font=self.f_small, fill=lv(Q['attr']))
            bb = ds.textbbox(xy, att, font=self.f_small)
            self.obst_static.append((bb[0] - 3, bb[1] - 3, bb[2] + 3, bb[3] + 3))
        if self.bands and sq:
            self._colour_key(ds)
        if self.via:                        # a public feed's attribution, bottom right of the scope
            xy = (self.SW - self.m, (SH if sq else S) - self.m)
            ds.text(xy, self.via, font=self.f_small, fill=lv(Q['attr']), anchor="rd")
            bb = ds.textbbox(xy, self.via, font=self.f_small, anchor="rd")
            self.obst_static.append((bb[0] - 3, bb[1] - 3, bb[2] + 3, bb[3] + 3))
        self.static = st.point(self.canon) if self.canon else st
        self.ex_static = ex
        self._cheap_clamp = bool(self.canon) or ex.getextrema()[1] >= self.lk.ramp_n   # the slow path needs the clamp
        self.fixed = self.static

    def _key_geom(self, f) -> tuple[int, int, int, int, tuple, str]:
        """Size of the altitude colour key in font ``f``: swatch width and height, total width and height, labels, unit."""
        k = self.k
        lab = looks_mod.ALT_LABELS_FT if self.units == "aviation" else looks_mod.ALT_LABELS_M
        unit = "" if self.units == "aviation" else "km"
        sw = max(round(30 * k), max(round(f.getlength(s)) for s in lab[:7]) + max(6, round(8 * k)))
        sh = max(5, round(6 * k))
        uw = round(f.getlength(unit)) + round(6 * k) if unit else 0
        return sw, sh, 8 * sw + uw, sh + 3 + f.size + 2, lab, unit

    def _draw_key(self, d: ImageDraw.ImageDraw, x0: int, y0: int, f) -> None:
        """Eight band swatches with the band limits under their joints (and the unit after them in metric units)."""
        sw, sh, kw, kh, lab, unit = self._key_geom(f)
        d.rectangle((x0 - 4, y0 - 4, x0 + kw + 4, y0 + kh + 2), fill=0)
        for i in range(8):
            d.rectangle((x0 + i * sw, y0, x0 + (i + 1) * sw - 1, y0 + sh - 1), fill=looks_mod.BAND0 + i * 4 + 3)
        for i in range(7):
            d.text((x0 + (i + 1) * sw, y0 + sh + 3), lab[i], font=f, fill=self.cv(150), anchor="ma")
        if unit:
            d.text((x0 + kw, y0 + sh + 3), unit, font=f, fill=self.cv(150), anchor="ra")

    def _colour_key(self, ds: ImageDraw.ImageDraw) -> None:
        """The altitude colour key at the bottom left of a square scope, clear of the bearing labels, the credit line
        and the receiver; none on a scope too small for it (the flight list's colour chips remain). It is an obstacle
        for the data blocks."""
        k, f, SW, SH = self.k, self.f_ring, self.SW, self.SH
        _, _, kw, kh, _, _ = self._key_geom(f)
        self.key_box = None
        if kw > SW * 0.55:
            return
        m = max(8, round(12 * k))
        obst = self.obst_static
        # left edge: the margin, or just right of a bearing label there
        xs = sorted({m} | {round(o[2]) + 4 for o in obst if o[0] < SW * 0.06 and o[3] > SH * 0.6})
        for y0 in range(SH - round(14 * k) - 4 - kh, round(SH * 0.75), -2):    # above the bottom edge's ticks
            for x0 in xs:
                box = (x0 - 4, y0 - 4, x0 + kw + 4, y0 + kh + 2)
                if box[2] < SW and not any(box[0] < o[2] and o[0] < box[2] and box[1] < o[3] and o[1] < box[3] for o in obst):
                    self._draw_key(ds, x0, y0, f)
                    obst.append(box)
                    self.key_box = box
                    return

    def _edge_marks(self, ds: ImageDraw.ImageDraw) -> None:
        """Bearing ticks along the edges of a square scope (every 5 degrees, longer at 10 and 30) with the labels of
        every 30 just inside them. The label boxes are obstacles for the data blocks."""
        k = self.k
        lv, Q = self.lk.scale, self.q
        for b in range(0, 360, 5):
            x, y, nx, ny = self._edge_pt(b)
            ln = round((14 if b % 30 == 0 else 9 if b % 10 == 0 else 5) * k)
            ds.line((x, y, x + nx * ln, y + ny * ln), fill=lv(Q['tick'] if b % 10 == 0 else Q['tick_minor']))
        for b in range(0, 360, 30):
            txt = {0: "N", 90: "E", 180: "S", 270: "W"}.get(b, f"{b:03d}")
            f = self.f_cmp if b % 90 == 0 else self.f_ring
            x, y, nx, ny = self._edge_pt(b)
            tw, th = f.getlength(txt), f.size
            gap = round(18 * k)
            cx_ = min(max(x + nx * (gap + (tw / 2 if nx else 0)), tw / 2 + 3), self.SW - tw / 2 - 3)
            cy_ = min(max(y + ny * (gap + (th / 2 if ny else 0) - (3 if ny else 0)), th / 2 + 3), self.SH - th / 2 - 3)
            ds.text((cx_, cy_), txt, font=f, fill=lv(Q['cmp'] if b % 90 == 0 else Q['cmp_minor']), anchor="mm")
            self.obst_static.append((cx_ - tw / 2 - 3, cy_ - th / 2 - 3, cx_ + tw / 2 + 3, cy_ + th / 2 + 3))

    # ---- map -------------------------------------------------------------------------------------------------------
    def _attribution(self) -> str | None:
        if self.map_attribution:
            return sanitize(self.map_attribution)[:90]
        if self.map_mode == "tiles" and (self.map_tiles or DEFAULT_TILES) == DEFAULT_TILES:
            return OSM_ATTRIBUTION
        if self.map_mode == "detailed" and self._osm_on:
            return OSM_ATTRIBUTION
        return None

    def _map_layer(self):
        """The map as an ``L`` picture for the current (range, size, centre), or None (no map, not ready, failed).
        Vector: computed here, once per range. Tiles: fetched by a background job; the picture is None until it is
        ready (the scope shows without a map meanwhile; the static key changes when it arrives)."""
        if self.map_mode == "none" or self._home is None or self.range_km <= 0:
            return None
        rk = round(self.range_km, 3)
        if self.map_mode == "detailed":
            return self._detailed_layer(rk)
        key = (self.map_mode, rk, self._home, self.map_brightness, self.map_airports,
               round(self.view_de, 3), round(self.view_dn, 3))
        cached = self._map_img is not None and self._map_img[0] == key
        have = self._map_img[1] if cached else None
        if self.map_mode == "vector" and cached:
            return have
        proj = Proj(*self._home)
        if self.view_de or self.view_dn:        # a panned view: the map is centred on the view's centre
            proj = Proj(*proj.inv(self.view_de, self.view_dn))
        img = None
        if self.map_mode == "vector":
            try:
                img = render_vector((self.SW, self.SH), self.cx, self.cy, self.R, proj, rk,
                                    brightness=self.map_brightness, airports_on=self.map_airports,
                                    label_font=self.f_small, k=self.k, rect=self.square)
            except Exception as e:      # noqa: BLE001
                self._warn_once(f"vector map failed ({type(e).__name__})")
        else:
            job = self._jobs.get(key)
            retry = (job is not None and job.done.is_set() and (job.failed or job.partial)
                     and time.monotonic() - job.finished_at > RETRY_S)
            if retry:
                self._jobs.pop(key, None)   # failed or incomplete: ask again (fetched tiles come from the cache)
                job = None
            elif job is None and cached:
                return have                 # done earlier, its job since dropped
            if job is None and self._jobs:
                # a new view while another was asked for (zoom or pan keys): wait until the keys settle, so a
                # run of key presses does not fetch the tile sets of views nobody looks at
                if self._tile_want is None or self._tile_want[0] != key:
                    self._tile_want = (key, time.monotonic())
                if time.monotonic() - self._tile_want[1] < TILE_SETTLE_S:
                    return have if cached else self._stand_in(key)
            if job is None:
                for k_, j_ in list(self._jobs.items()):   # unfinished jobs of other views: stop their downloads
                    if not j_.done.is_set():
                        j_.cancel()
                        self._jobs.pop(k_, None)
                if self._tc is None:
                    try:
                        self._tc = TileCache(self.map_tiles or DEFAULT_TILES, self.tile_cache)
                    except ValueError as e:
                        self._warn_once(f"map_tiles: {e}")
                        self.map_mode = "none"
                        return None
                if len(self._jobs) > 4:
                    self._jobs.pop(next(iter(self._jobs)))
                br = self.map_brightness
                sq = self.square
                job = self._jobs[key] = TileJob(
                    self._tc, proj, rk, self.R, (self.SW, self.SH),
                    lambda p, r, R, S, z, got: render_tiles(p, r, R, S, z, got, brightness=br, rect=sq),
                    reach_km=reach_of((self.SW, self.SH), self.R, rk, sq))
            if not job.done.is_set():
                # not ready: the previous try's picture, or the last view's moved to this centre (a pan or a follow
                # step keeps its map instead of blinking off), or no map until it is; asked again next frame
                return have if cached else self._stand_in(key)
            img = job.result if job.result is not None else have
            if job.failed:
                self._warn_once("map tiles could not be fetched; the scope has no map")
        if img is not have or not cached:
            self._map_gen += 1          # a new picture (e.g. a retry filled the gaps): the static layer is redrawn
        self._map_img = (key, img)
        return img

    def _detailed_layer(self, rk: float):
        """``map: detailed`` (osmmap.py): the local OpenStreetMap extract once it is built; the bundled vector map
        while it is being downloaded or when that failed (one warning, no position)."""
        area = area_for(self._home, **self.osm_opts)
        ready = area.ready
        self._osm_on = ready
        if area.state == "failed":
            self._warn_once("detailed map not available; using the vector map")
        key = ("detailed", rk, self._home, self.map_brightness, self.map_airports, round(self.view_de, 3),
               round(self.view_dn, 3), ready, self.map_labels)
        if self._map_img is not None and self._map_img[0] == key:
            return self._map_img[1]
        proj = Proj(*self._home)
        if self.view_de or self.view_dn:
            proj = Proj(*proj.inv(self.view_de, self.view_dn))
        img = None
        try:
            if ready:
                img = render_detailed(
                    area, (self.SW, self.SH), self.cx, self.cy, self.R, proj, rk, brightness=self.map_brightness,
                    labels=self.map_labels, label_font=self.f_small, airports_on=self.map_airports, k=self.k,
                    rect=self.square)
            else:
                img = render_vector((self.SW, self.SH), self.cx, self.cy, self.R, proj, rk, brightness=self.map_brightness,
                                    airports_on=self.map_airports, label_font=self.f_small, k=self.k, rect=self.square)
        except Exception as e:      # noqa: BLE001
            self._warn_once(f"detailed map failed ({type(e).__name__})")
        self._map_gen += 1
        self._map_img = (key, img)
        return img

    def _stand_in(self, key: tuple):
        """The last tile picture moved to the view's new centre while that one is fetched (same range only), or None.
        Not stored: the real picture replaces it as soon as its job is done."""
        if self._map_img is None or self._map_img[1] is None or self._map_img[0][:5] != key[:5]:
            return None
        old = self._map_img[0]
        if self._stand is not None and self._stand[0] == (old, key):
            return self._stand[1]
        k = self.R / self.range_km
        dx, dy = round((old[5] - key[5]) * k), round((key[6] - old[6]) * k)
        if (abs(dx) >= self.SW or abs(dy) >= self.SH) if self.square else math.hypot(dx, dy) >= self.R:
            return None
        img = Image.new("L", (self.SW, self.SH), 0)
        img.paste(self._map_img[1], (dx, dy))
        if not self.square:
            mask = Image.new("L", (self.SW, self.SH), 0)
            ImageDraw.Draw(mask).ellipse((self.cx - self.R, self.cy - self.R, self.cx + self.R, self.cy + self.R), fill=255)
            img = ImageChops.multiply(img, mask)
        self._stand = ((old, key), img)
        self._map_gen += 1          # the static layer is redrawn with it (and again when the real picture comes)
        return img

    def _warn_once(self, msg: str) -> None:
        if msg not in self._warned:
            self._warned.add(msg)
            log.warning("%s", msg)

    # ---- blips: a closed form of t ---------------------------------------------------------------------------------
    def _hits(self, tr: Track, t: float, period: float) -> tuple[int, list[tuple[float, float, float]]]:
        """Last NHITS beam crossings of the track as of t, newest first: (m, [(tau, e, n), ...]). Crossing m solves
        ``tau = P*(m + bearing(tau))`` (3 fixed-point iterations); the position is the track's at ``tau``."""
        P = period

        def brg(tau: float) -> float:
            e, n = tr.pos(tau)
            return (math.atan2(e - self.view_de, n - self.view_dn) / (2 * math.pi)) % 1.0

        def cross(m: int) -> float:
            tau = P * (m + brg(t))
            for _ in range(3):
                tau = P * (m + brg(tau))
            return tau

        m0 = math.floor(t / P - brg(t))
        if cross(m0) > t:
            m0 -= 1
        vk = (self.view_de, self.view_dn, P)
        hc = tr.hit_cache
        if hc is None or hc[0] != vk:
            hc = tr.hit_cache = (vk, {})
        solved = hc[1]
        for m in [m for m in solved if m <= m0 - NHITS]:       # crossings older than the window
            del solved[m]
        out = []
        for m in range(m0, m0 - NHITS, -1):
            hit = solved.get(m)
            if hit is None:
                tau = cross(m)
                e, n = tr.pos(tau)
                hit = solved[m] = (tau, e, n)
            out.append(hit)
        return m0, out

    def _layout(self, t: float, shown: list) -> None:
        """Steady overlay for the current hits: older hits, position marks, leaders, emergency rings, data blocks.
        Rebuilt only when a beam crossing changed a position, a track appeared or went, or new facts came."""
        R, cx, cy = self.R, self.cx, self.cy
        im = self.static.copy()
        d = ImageDraw.Draw(im)
        cv = self.cv
        blips = []                              # (track, x, y, hits px, dim)
        self._sel_pos = {tr.key: hits[0][1:] for tr, hits in shown if tr.key == self.sel}   # (e, n) of the selected one
        for tr, hits in shown:
            pts = [self._px(e, n) for _, e, n in hits]
            blips.append((tr, pts[0][0], pts[0][1], pts, COAST_CEIL if tr.coasting(t) else 1.0))
        obst = list(self.obst_static)
        soft: list[tuple] = []                   # history dots and speed vectors: a data block avoids them if it can
        for tr, x, y, pts, dm in blips:          # track history: the selected flight's line, the others' fading dots
            if tr.key == self.sel:
                path = [self._px(e, n) for e, n in tr.trail] + [(x, y)]
                nseg = len(path) - 1
                for k in range(nseg):
                    (ax, ay), (bx, by) = path[k], path[k + 1]
                    if (ax - bx) ** 2 + (ay - by) ** 2 < 0.25:
                        continue
                    seg = self._clip(ax, ay, bx, by)   # a zoomed or panned view: stay in the scope
                    if seg is None:
                        continue
                    f = (k + 1) / nseg               # 0 = oldest segment .. 1 = the one ending at the aircraft
                    d.line(seg, fill=cv((TRAIL_SEL[0] + (TRAIL_SEL[1] - TRAIL_SEL[0]) * f) * dm), width=3)
        icon = FLOOR if self.sweeping else ICON      # without a sweep nothing lights the blips: draw them at full level
        dot_k = min(1.0, max(0.5, R / 270))          # history dots shrink on a small scope (no blobs at 320x200)
        for tr, x, y, pts, dm in blips:
            obst.append((x - 9, y - 9, x + 9, y + 9))
            dots = self._history(tr, x, y) if tr.key != self.sel else []
            if not dots and tr.key != self.sel:      # no trail from the source: the beam's older hits
                dots = [(px, py, 62 * 0.78 ** (k - 1)) for k, (px, py) in enumerate(pts[1:], 1)]
            band = self._band(tr.ac) if self.bands and not tr.coasting(t) and not tr.ac.ground else None
            for px, py, lv in dots:
                rr = (1.2 + 0.9 * lv / HIST_LEVELS[0]) * dot_k * (0.75 if self.lk.symbol == "atc" else 1.0)   # atc: small plots
                col = cv(lv * dm) if band is None else looks_mod.BAND0 + band * 4 + min(3, round(3 * lv / HIST_LEVELS[0]))
                d.ellipse((px - rr, py - rr, px + rr, py + rr), fill=col)
                soft.append((px - 4, py - 4, px + 4, py + 4))
            if self.modern:
                self._symbol(d, tr, x, y, dm, band, t)
            elif self._plane_ok(tr.ac):
                self._plane(d, x, y, tr.ac.track, cv(icon * dm))
            else:
                d.ellipse((x - 2.4, y - 2.4, x + 2.4, y + 2.4), fill=cv(icon * dm))
        for tr, x, y, pts, dm in blips:          # speed vectors and selection rings
            a = tr.ac
            vec = self._vector(a, x, y)
            if vec:
                seg = self._clip(*vec)
                if seg:
                    d.line(seg, fill=self.sel_acc + 2 if self.modern and tr.key == self.sel else cv(170 * dm))
                    ln = math.hypot(seg[2] - seg[0], seg[3] - seg[1])
                    for s_ in range(1, int(ln // 9) + 1):
                        u = s_ * 9 / ln
                        mx, my = seg[0] + (seg[2] - seg[0]) * u, seg[1] + (seg[3] - seg[1]) * u
                        soft.append((mx - 4, my - 4, mx + 4, my + 4))
            if a.emergency:                        # the ring itself flashes in render (_emg_rings); room for it here
                r = self._emg_r() + 2
                obst.append((x - r, y - r, x + r, y + r))
            if tr.key == self.sel:                 # the selection: a bright ring, clear of the aircraft icon
                rr = max(16.0, self.R / 30)
                d.ellipse((x - rr, y - rr, x + rr, y + rr), outline=(self.sel_acc if self.modern else AMBER) + 3, width=3)
                obst.append((x - rr - 2, y - rr - 2, x + rr + 2, y + rr + 2))
        self.labels = []
        if self.labels_on:
            self._blocks(im, d, blips, obst, soft)
        # anti-aliased text lands between palette steps: fold the overlay onto the panel's colours (accents stay)
        self.fixed = im.point(self.fold_lut)

    def _history(self, tr: Track, x: float, y: float) -> list[tuple[float, float, float]]:
        """Up to HIST_DOTS history dots (px, py, level), newest brightest: the source's trail points, evenly picked,
        inside the scope and not on top of the aircraft or of each other."""
        trail = tr.trail
        n = len(trail)
        if n == 0:
            return []
        idx = list(range(n - 1, -1, -1)) if n <= HIST_DOTS else sorted({round(n - 1 - k * (n - 1) / (HIST_DOTS - 1))
                                                                       for k in range(HIST_DOTS)}, reverse=True)
        out: list[tuple[float, float, float]] = []
        last = (x, y)
        hi, lo = HIST_LEVELS
        for rank, i in enumerate(idx):
            e, nn = trail[i]
            if not self._visible(e, nn):
                continue
            px, py = self._px(e, nn)
            if math.hypot(px - last[0], py - last[1]) < 4:
                continue
            last = (px, py)
            out.append((px, py, hi - (hi - lo) * rank / max(1, len(idx) - 1)))
        return out

    def _vector(self, a: Aircraft, x: float, y: float) -> tuple[float, float, float, float] | None:
        """The speed vector: where the aircraft is in one minute on its track at its speed, cut at VECTOR_MAX of the
        radius (None when it is slow, on the ground, without a track, or the line would be too short to read)."""
        if a.track < 0 or a.gs < 30 or a.ground:
            return None
        px_per_km = self.R / self.range_km
        ln = min(a.gs * NM_KM / 60.0 * VECTOR_MIN * px_per_km, self.R * VECTOR_MAX)
        s0 = max(6.0, self.R / 52) * 1.2 if self._plane_ok(a) else 5.0
        if self.lk.symbol == "atc":
            s0 = self.sq_h + 3.0
        if ln < s0 + 6:
            return None
        vx, vy = math.sin(math.radians(a.track)), -math.cos(math.radians(a.track))
        return x + vx * s0, y + vy * s0, x + vx * ln, y + vy * ln

    def _emg_rings(self, d: ImageDraw.ImageDraw, shown: list, ph: int) -> None:
        """The emergency rings (squawk 7500/7600/7700 or the emergency flag): two phases at 1 Hz, bright and dim, so the
        ring flashes and never disappears; text never flashes."""
        for tr, hits in shown:
            if not tr.ac.emergency:
                continue
            x, y = self._px(hits[0][1], hits[0][2])
            r = self._emg_r()
            d.ellipse((x - r, y - r, x + r, y + r), outline=self.emc + (3 if ph else 1), width=3 if ph else 2)

    def _emg_r(self) -> float:
        """Radius of the emergency ring: round the icon, inside the shortest leader (the data block stays clear)."""
        return min(LEADS[0] - 4.0, max(12.0, max(6.0, self.R / 52) * 1.7))

    def _emg_phase(self, t: float, shown: list) -> int:
        if not any(tr.ac.emergency for tr, _ in shown):
            return 0
        return int(t) % 2 if self.flash else 1

    # a small aircraft seen from above, nose up, in units of its half-length (right half; mirrored)
    _PLANE_R = ((0.0, -1.0), (0.13, -0.78), (0.13, -0.28), (1.0, 0.16), (1.0, 0.32), (0.13, 0.12), (0.1, 0.62),
                (0.42, 0.84), (0.42, 0.98), (0.0, 0.88))

    def _band(self, a: Aircraft) -> int | None:
        """The altitude band 0..7 of an aircraft, None without a known altitude (and on the ground)."""
        if a.ground or a.alt in (ALT_GROUND, ALT_UNKNOWN):
            return None
        return looks_mod.band_of(a.alt)

    def _symbol(self, d: ImageDraw.ImageDraw, tr: Track, x: float, y: float, dm: float, band: int | None, t: float) -> None:
        """The aircraft symbol of the atc and tracker looks. atc: an open square with a centre dot (a diamond on the
        ground); tracker: the plane icon with a dark outline (a diamond on the ground). Colour: grey on the ground and
        while coasting, the altitude band's when colouring by altitude, else the look's white."""
        a = tr.ac
        cv = self.cv
        if tr.coasting(t):
            col = self.watch_acc + 1 if a.watched else cv(135)
        elif a.watched:
            col = self.watch_acc + 3
        elif a.ground:
            col = cv(150)
        elif band is not None:
            col = looks_mod.BAND0 + band * 4 + 3
        elif self.bands:                       # no altitude known: grey
            col = cv(150)
        else:
            col = cv(ICON * dm)
        h = self.sq_h
        if a.ground:
            d.polygon([(x, y - h - 1), (x + h + 1, y), (x, y + h + 1), (x - h - 1, y)], fill=0, outline=col, width=2)
        elif self.lk.symbol == "atc":
            d.rectangle((x - h, y - h, x + h, y + h), fill=0, outline=col, width=2)
            d.rectangle((x - 1, y - 1, x, y), fill=col)
        elif self._plane_ok(a):
            self._plane(d, x, y, a.track, 0, grow=1.28)
            self._plane(d, x, y, a.track, col)
        else:
            d.ellipse((x - 4.2, y - 4.2, x + 4.2, y + 4.2), fill=0)
            d.ellipse((x - 2.8, y - 2.8, x + 2.8, y + 2.8), fill=col)

    def _plane_ok(self, a: Aircraft) -> bool:
        return self.icon == "plane" and a.track >= 0 and not a.ground

    def _plane(self, d: ImageDraw.ImageDraw, x: float, y: float, track: float, fill: int, grow: float = 1.0) -> None:
        """The aircraft icon at (x, y), nose along the track (degrees from north, clockwise)."""
        s = max(6.0, self.R / 52) * grow
        c, sn = math.cos(math.radians(track)), math.sin(math.radians(track))
        pts = list(self._PLANE_R) + [(-px, py) for px, py in reversed(self._PLANE_R[1:-1])]
        d.polygon([(x + (px * c - py * sn) * s, y + (px * sn + py * c) * s) for px, py in pts], fill=fill)

    def _blocks(self, im: Image.Image, d: ImageDraw.ImageDraw, blips: list, obst: list, soft: list = ()) -> None:
        """Data blocks: emergencies first, then nearest first; a block keeps its slot until it really collides; line
        2 goes before a block is dropped, and a block that fits nowhere gets none (text is never shrunk). ``soft``
        obstacles (history dots, speed vectors) are avoided when a slot is free of them, else crossed: the text has a
        dark halo, and a block matters more than a dot under it."""
        R, cx, cy = self.R, self.cx, self.cy
        sq = self.square
        cv = self.cv
        f1, f2 = self.f_cs, self.f_l2
        gx, gy = f2.size * 0.9, 4
        lh1, lh2 = f1.size + 3, f2.size + 3
        order = sorted(blips, key=lambda b: (b[0].key != self.sel, not b[0].ac.emergency, math.hypot(b[1] - cx, b[2] - cy)))
        placed: list[tuple] = []
        for tr, x, y, pts, dm in order:
            is_sel = tr.key == self.sel
            if len(placed) >= self.max_labels and not tr.ac.emergency and not is_sel:
                tr.slot = None
                continue
            a = tr.ac
            l1 = sanitize(a.callsign)
            inv = self.modern and a.emergency      # inverse video: dark callsign (and the code) on a red bar
            if inv and a.squawk in EMERGENCY_SQUAWKS:
                l1 = f"{l1} {a.squawk:04d}".strip()
            l2 = self._line2(a)
            l3 = self._sel_line(a, self._sel_pos[tr.key]) if is_sel else ""
            w1, w2, w3 = d.textlength(l1, font=f1) + (8 if inv else 0), d.textlength(l2, font=f2), d.textlength(l3, font=f2)

            def box(lead: int, di: int, lines: int):
                dx, dy = DIRS[di]
                n = math.hypot(dx, dy)
                px, py = x + dx / n * LEADS[lead], y + dy / n * LEADS[lead]
                bw = max(w1, w2, w3) if lines == 3 else max(w1, w2) if lines == 2 else w1
                bh = lh1 + lh2 * (lines - 1)
                x0 = px if dx > 0 else px - bw if dx < 0 else px - bw / 2
                y0 = py if dy > 0 else py - bh if dy < 0 else py - bh / 2
                return (x0, y0, x0 + bw, y0 + bh), (px, py)

            def free(b, strict: bool) -> bool:
                for q in (b[0], b[2]):
                    for r in (b[1], b[3]):
                        if sq:
                            if not (6 <= q <= self.SW - 6 and 6 <= r <= self.SH - 6):
                                return False      # a corner outside the scope rectangle
                        elif math.hypot(q - cx, r - cy) > R - 6:
                            return False          # a corner outside the scope circle
                for o in (itertools.chain(obst, soft) if strict else obst):
                    if o[0] <= x + 9 and o[2] >= x - 9 and o[1] <= y + 9 and o[3] >= y - 9:
                        continue                   # own blip / own marks
                    if _hit(b, o, 2, 2):
                        return False
                return not any(_hit(b, p, gx, gy) for p in placed)

            cands = [(le, di, lines) for lines in ((3, 2, 1) if is_sel else (2, 1)) for le in range(2) for di in range(8)]
            kept = [(tr.slot, False)] if tr.slot and (tr.slot[2] == 3) == is_sel else []   # a dot never moves a block
            choice = None
            for (le, di, lines), strict in kept + [(c, True) for c in cands] + [(c, False) for c in cands]:
                b, anchor = box(le, di, lines)
                if free(b, strict):
                    choice = (le, di, lines, b, anchor)
                    break
            if not choice:
                tr.slot = None
                continue
            le, di, lines, b, (axp, ayp) = choice
            tr.slot = (le, di, lines)
            placed.append(b)
            self.labels.append((tr.key, lines, b))
            ux, uy = DIRS[di]
            nn = math.hypot(ux, uy)
            d.line((x + ux / nn * 6, y + uy / nn * 6, axp, ayp),
                   fill=(self.sel_acc + 1 if self.modern else cv(150 * dm)) if is_sel else cv(96 * dm))
            if self.modern:
                self._flat_text(im, d, b, a, (l1, l2, l3), lines, is_sel, dm, inv)
            elif is_sel:                       # the full label: bright callsign, the rest in the accent's top level
                col = self.emc if a.emergency else AMBER
                self._accent(im, (b[0], b[1]), l1, f1, col, halo=True)
                for i, ln in enumerate((l2, l3)[:lines - 1]):
                    self._accent(im, (b[0], b[1] + lh1 + lh2 * i), ln, f2, col, halo=True)
            elif a.emergency:
                self._accent(im, (b[0], b[1]), l1, f1, self.emc, halo=True)
                if lines == 2:
                    self._accent(im, (b[0], b[1] + lh1), l2, f2, self.emc, halo=True)
            elif a.watched:
                self._accent(im, (b[0], b[1]), l1, f1, self.watch_acc, halo=True)
                if lines == 2:
                    self._text(im, (b[0], b[1] + lh1), l2, f2, cv(175 * dm))
            else:
                self._text(im, (b[0], b[1]), l1, f1, cv((150 if a.ground else 220) * dm))
                if lines == 2:
                    self._text(im, (b[0], b[1] + lh1), l2, f2, cv(175 * dm))

    def _line2(self, a: Aircraft) -> str:
        """Line 2 of a data block in the page's style (``data``, else the look's)."""
        st = self.data_style
        if st == "tracker":                      # FL350↑ 480kt  (feet below the transition altitude)
            return tracker_data(a, self.units)
        if st == "atc":                          # 340↓45 A320
            return sanitize(f"{atc_data(a, self.units)} {a.type}".strip())
        return sanitize(f"{label_data(a, self.units) if st == 'atc_old' else plain_data(a, self.units)} {a.type}".strip())

    def _flat_text(self, im: Image.Image, d: ImageDraw.ImageDraw, b: tuple, a: Aircraft, ls: tuple, lines: int,
                   is_sel: bool, dm: float, inv: bool) -> None:
        """A data block in the atc or tracker look. Emergency: callsign and code in inverse video (dark on a red bar),
        line 2 red. Selected: the look's selection colour. Else atc: bright callsign, grey data; tracker: the callsign
        in the altitude band's colour, grey data."""
        f1, f2 = self.f_cs, self.f_l2
        lh1, lh2 = f1.size + 3, f2.size + 3
        cv = self.cv
        l1, l2, l3 = ls
        band = self._band(a) if self.bands and dm >= 1.0 else None
        rest = [l2, l3][:lines - 1]
        if inv:
            w = f1.getlength(l1) + 8
            d.rectangle((b[0], b[1] - 1, b[0] + w, b[1] + lh1 - 3), fill=self.emc + 3)
            self._inverse(im, (b[0] + 4, b[1]), l1, f1, self.emc)
            for i, ln in enumerate(rest):
                self._accent(im, (b[0], b[1] + lh1 + lh2 * i), ln, f2, self.emc, halo=True)
            return
        if a.watched and not is_sel:
            self._accent(im, (b[0], b[1]), l1, f1, self.watch_acc, halo=True)
            for i, ln in enumerate(rest):
                self._text(im, (b[0], b[1] + lh1 + lh2 * i), ln, f2, cv(150 * dm))
            return
        if is_sel:
            self._accent(im, (b[0], b[1]), l1, f1, self.sel_acc, halo=True)
            for i, ln in enumerate(rest):
                self._accent(im, (b[0], b[1] + lh1 + lh2 * i), ln, f2, self.sel_acc, halo=True)
            return
        if band is not None:
            self._accent(im, (b[0], b[1]), l1, f1, looks_mod.BAND0 + band * 4, halo=True)
        else:
            self._text(im, (b[0], b[1]), l1, f1, cv((150 if a.ground else 225) * dm))
        for i, ln in enumerate(rest):
            self._text(im, (b[0], b[1] + lh1 + lh2 * i), ln, f2, cv(175 * dm))

    def _inverse(self, im: Image.Image, xy, text: str, font_, acc: int) -> None:
        """Dark text on a bar of accent ``acc`` (its top level), anti-aliased with the accent's lower levels."""
        xy = (round(xy[0]), round(xy[1]))      # whole pixels (see _accent)
        box = ImageDraw.Draw(im).textbbox(xy, text, font=font_)
        box = (max(0, int(box[0]) - 1), max(0, int(box[1]) - 1), min(im.width, int(box[2]) + 2), min(im.height, int(box[3]) + 2))
        if box[2] <= box[0] or box[3] <= box[1]:
            return
        m = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
        ImageDraw.Draw(m).text((xy[0] - box[0], xy[1] - box[1]), text, font=font_, fill=255)
        lut = [acc + 3 if v < 24 else acc + 2 if v < 64 else acc + 1 if v < 112 else acc if v < 160 else 0 for v in range(256)]
        im.paste(m.point(lut), box[:2], m.point([255 if v >= 24 else 0 for v in range(256)]))

    def _sel_line(self, a: Aircraft, pos: tuple[float, float]) -> str:
        """Third line of the selected flight's label: registration, squawk, distance and bearing from the receiver."""
        e, n = pos
        brg = math.degrees(math.atan2(e, n)) % 360
        sq = f"SQK {a.squawk:04d}  " if a.squawk >= 0 else ""
        if a.reg:
            sq = f"{a.reg}  {sq}"
        return f"{sq}{fmt_dist(math.hypot(e, n), self.units)} {dist_unit(self.units)} {brg:03.0f}\u00b0"

    # ---- per frame -----------------------------------------------------------------------------------------------
    def render(self, t: float) -> Image.Image:
        self._last_t = t
        self._follow_step(t)
        self._ensure_static()
        if not self.sweeping:
            return self._render_steady(t)
        S, R, cx, cy = self.S, self.R, self.cx, self.cy
        a = self._phase(t)
        P = self.period
        shown = []
        if self.no_data_since is None:
            for tr in self.tracks:
                if t - tr.t_fix > self._coast_s(P):
                    continue                                 # coasted long enough: dropped with its block
                m0, hits = self._hits(tr, t, P)
                if self._visible(hits[0][1], hits[0][2]):
                    shown.append((tr, [h for h in hits if self._visible(h[1], h[2])], m0))
        sig = (self._gen, self._view_key(), self.sel, tuple((tr.key, m0, tr.coasting(t)) for tr, _, m0 in shown))
        if sig != self._sig:
            self._sig = sig
            self._layout(t, [(tr, hits) for tr, hits, _ in shown])
            self._shown = [(tr, hits) for tr, hits, _ in shown]
        shown = self._shown
        a16 = int(a * 65536) & 65535
        decay = self._decay_image_cheap(a16) if self.cheap_fade else self._decay_image(a16)
        lit = ImageChops.multiply(decay, self.ex_static)
        if self.cheap_fade:
            # #174, short of CPU: no dither (about 0.7 ms of 1080p) and, where the product cannot leave the ramp and
            # no colours fold (no canon table), no clamp either (0.4 ms); the exact path below is untouched
            if self._cheap_clamp:
                lit = lit.point(self.clamp_lut)
        else:
            if self.dither_img is not None:
                lit = ImageChops.add(lit, self.dither_img)       # 0..3 ramp steps: a panel step is about 4
            lit = lit.point(self.clamp_lut)                  # clamp to the ramp and fold equal panel colours
        scope = ImageChops.lighter(lit, self.fixed)
        d = ImageDraw.Draw(scope)
        cv = self.cv
        for tr, hits in shown:                               # the flare: a closed form of the age since the hit
            if tr.coasting(t):
                continue
            q = (t - hits[0][0]) / P
            fr = 0.55 * math.exp(-q * 360 / self.fast_deg) + 0.45 * math.exp(-q * 2.4)
            if fr < 0.04:
                continue
            v = FLOOR + (RAMP - 1 - FLOOR) * fr
            x, y = self._px(hits[0][1], hits[0][2])
            if fr > 0.5:
                rh = 3.4 + 2.2 * fr
                d.ellipse((x - rh, y - rh, x + rh, y + rh), fill=cv(v * 0.45))
            if self._plane_ok(tr.ac):
                if fr > 0.5:
                    self._plane(d, x, y, tr.ac.track, cv(v * 0.45), grow=1.0 + 0.5 * fr)
                self._plane(d, x, y, tr.ac.track, cv(v))
                continue
            rr = 2.0 + 1.5 * fr
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=cv(v))
        if any(tr.ac.emergency for tr, _ in shown):
            self._emg_rings(d, shown, int(t) % 2 if self.flash else 1)
        if self.square:                                      # the trace runs to the edge of the rectangle
            bx, by = self._edge_pt(a * 360)[:2]
        else:
            bx, by = self._xy(a * 360, R)                    # the trace: three lines, centre brightest
        bl = math.hypot(bx - cx, by - cy) or 1.0
        ux, uy = (by - cy) / bl, -(bx - cx) / bl             # unit normal to the beam
        for off, v in ((-1.0, 120), (0.0, 200), (1.0, 120)):
            d.line((cx + ux * off, cy + uy * off, bx + ux * off, by + uy * off), fill=cv(v))
        return self._compose(scope, t, shown)

    def _decay_image(self, a16: int) -> Image.Image:
        """theta mapped through lut[theta] = D((a16 - theta) mod 65536): a slice of the reversed table doubled, as
        bytes. The core point() skips Pillow's Python rounding of a 65536-entry list (the values are ints 0..255)."""
        r2 = self._r2
        if r2 is None or self._r2_of is not self.D:
            r2 = self._r2 = bytes(reversed(self.D)) * 2
            self._r2_of = self.D
        s = (65535 - a16) % 65536
        lut = r2[s:s + 65536]
        theta = self.theta
        try:
            return theta._new(theta.im.point(lut, "L"))
        except Exception:      # noqa: BLE001 semi-private Pillow API missing or changed: the public call
            return theta.point(list(lut), "L")

    def _decay_image_cheap(self, a16: int) -> Image.Image:
        """Same as _decay_image with the bearing cut to 256 steps: an 8 bit to 8 bit point() with a 256 entry table (the
        decay at the middle of each step). The tail steps by about 1.4 degrees; the exact path is not touched."""
        r2 = self._r2
        if r2 is None or self._r2_of is not self.D:
            r2 = self._r2 = bytes(reversed(self.D)) * 2
            self._r2_of = self.D
        s = (65535 - a16) % 65536
        lut = r2[s + 128:s + 65536:256]
        im = self.theta8
        try:
            return im._new(im.im.point(lut, "L"))
        except Exception:      # noqa: BLE001 semi-private Pillow API missing or changed: the public call
            return im.point(list(lut), "L")

    def _render_steady(self, t: float) -> Image.Image:
        """Sweep off: no beam, no afterglow, no flares; every blip stays at its latest reported position. The picture
        is a function of the data and of the state shown, not of time: the same image object comes back until
        one of them changes (the pump then has nothing to diff, encode or send)."""
        P = self.period
        shown: list[tuple[Track, list[tuple[float, float, float]]]] = []
        if self.no_data_since is None:
            for tr in self.tracks:
                if t - tr.t_fix > self._coast_s(P):
                    continue
                if self._visible(tr.ac.e, tr.ac.n):
                    shown.append((tr, [(tr.t_fix, tr.ac.e, tr.ac.n)]))
        crit, warn = self.alert[:2]
        phase = (int(t) % 2 if self.flash else 1) if (crit or warn) else 0
        key = (self._static_key, self._gen, self.sel, self.focus, tuple((tr.key, tr.coasting(t)) for tr, _ in shown),
               self.no_data_since,
               self.alert, phase, self._hints, int(t) // 60, self._help,
               self._banner[:5], (int(t) % 2 if self._banner and self._banner[3] else 0), self._emg_phase(t, shown))
        if self._steady is not None and self._steady[0] == key:
            return self._steady[1]
        self._layout(t, shown)
        self._shown = shown
        self._sig = None
        scope = self.fixed
        if any(tr.ac.emergency for tr, _ in shown):
            scope = scope.copy()
            self._emg_rings(ImageDraw.Draw(scope), shown, self._emg_phase(t, shown))
        out = self._compose(scope, t, shown)
        self._steady = (key, out)
        return out

    def _compose(self, scope: Image.Image, t: float, shown: list) -> Image.Image:
        """The finished picture: scope, panel (or counts), help, key bar, alert border."""
        cx, cy, R = self.cx, self.cy, self.R
        if self.no_data_since is not None:
            scope = scope.point(self.dim_lut)
            self._accent(scope, (cx, cy + R * 0.55), f"NO DATA since {time.strftime('%H:%MZ', time.gmtime(self.no_data_since))}",
                         self.f_hdr, AMBER, "mm")
        out = Image.new("L", (self.w, self.h), 0)
        out.paste(scope, (self.ox, 0))
        lay = self.layout
        if lay.box:
            self._draw_panel(t, shown)
            out.paste(self._panel, lay.box[:2])
        else:
            hud = self._hud(t)
            out.paste(hud, (self.m, self.m))
        self._draw_focus(out, scope.size)
        self._paste_help(out)
        self._paste_hints(out)
        self._paste_banner(out, t)
        crit, warn = self.alert[:2]
        if crit or warn:
            ph = int(t) % 2 if self.flash else 1             # two phases at 1 Hz, border cells only
            col = (self.emc if crit else AMBER) + (3 if ph else 1)
            ImageDraw.Draw(out).rectangle((0, 0, self.w - 1, self.h - 1), outline=col, width=max(4, self.m // 6))
            if self.night and not crit:
                from ttywall.render.gfx.studioclock import dash_border
                dash_border(ImageDraw.Draw(out), (self.w, self.h), max(4, self.m // 6), 0)
        return out

    def _draw_focus(self, out: Image.Image, scope_size: tuple[int, int]) -> None:
        """Radar control's focus (Tab): a thin frame in the look's highlight colour round the scope (map) or round the
        flight panel (list), so the arrows' job is visible in every look."""
        if not self.focus:
            return
        lay = self.layout
        if self.focus == "list" and lay.box and lay.show_list:
            x, y, w, h = lay.box
        elif self.focus == "map":
            x, y, (w, h) = self.ox, 0, scope_size
        else:
            return
        wd = max(2, self.w // 640)
        ImageDraw.Draw(out).rectangle((x, y, x + w - 1, y + h - 1), outline=self.hl + 3, width=wd)

    # ---- key bar and help --------------------------------------------------------------------------------------------
    def _hint_strip(self, items: tuple, note: str, message: str) -> tuple[Image.Image, int, int] | None:
        """(strip, x, y): the key bar in the strip reserved at the bottom of the picture, keys bright and labels grey,
        the least important hints dropped until it fits the width."""
        if not self.bar_h:
            return None
        f = self.f_bar
        gap = f.size
        draw = ImageDraw.Draw(Image.new("L", (1, 1)))
        chosen = list(items)
        left, right = self.m, self.w - self.m
        while True:
            segs: list[tuple[str, str]] = []   # (kind, text): k key, l label, n note, m message
            if message:
                segs.append(("m", message))
            else:
                for key, label, _r in sorted(chosen, key=lambda h: items.index(h)):
                    kt = hint_key_text(key.replace("<^v>", "\u2190\u2191\u2193\u2192"), True)
                    segs += [("k", kt), ("l", label)] if label else [("k", kt)]
            if note:
                segs.insert(0, ("n", note))
            if not segs:
                return None
            xs, x = [], 0
            for i, (kind, text) in enumerate(segs):
                if i and (kind in ("k", "n", "m") or segs[i - 1][0] in ("n", "m")):
                    x += gap * 2
                elif i:
                    x += round(gap * 0.5)
                xs.append(x)
                x += round(draw.textlength(text, font=f))
            if x <= right - left:
                break
            drop = [h for h in chosen if h[2] > 0]
            if message or not drop:
                return None
            chosen.remove(max(drop, key=lambda h: h[2]))
        hh = self.bar_h - 4
        im = Image.new("L", (x + 8, hh), 0)
        for (kind, text), sx in zip(segs, xs):
            ty = (hh - f.size) // 2 - 1
            if kind == "k":
                self._accent(im, (sx, ty), text, f, self.hl)
            elif kind == "l":
                ImageDraw.Draw(im).text((sx, ty), text, font=f, fill=self.cv(150))
            else:
                self._accent(im, (sx, ty), text, f, self.emc if kind == "m" else self.hl)
        return (im.point(self.canon) if self.canon else im), left, self.h - self.bar_h + 2

    def _paste_hints(self, out: Image.Image) -> None:
        if not any(self._hints) or not self.bar_h:
            return
        key = (self._hints, self.layout, self.size)
        if self._hint_img is None or self._hint_img[0] != key:
            got = self._hint_strip(*self._hints)
            self._hint_img = (key, *(got or (None, 0, 0)))
        _, im, x, y = self._hint_img
        if im is not None:
            out.paste(im, (x, y))

    def _paste_banner(self, out: Image.Image, t: float) -> None:
        """A message (docs/messages.md): title and text in one line across the top, framed in the severity colour; a
        flashing one alternates a filled bar and a framed one (the page's own two phases)."""
        if not self._banner:
            return
        sev, flash = self._banner[0], self._banner[3]
        ph = int(t) % 2 if flash else 0
        key = (self._banner[:5], ph, self.size)
        if self._banner_img is None or self._banner_img[0] != key:
            f = self.f_hdr
            bh = f.size + 16
            bw = self.w - 2 * self.m
            im = Image.new("L", (bw, bh), 0)
            d = ImageDraw.Draw(im)
            base = {"crit": self.emc, "warn": AMBER}.get(sev)
            from ttywall.render.messages import picture_line

            line = picture_line(self._banner, lambda s: f.getlength(s) <= bw - 24)
            if ph:
                d.rectangle((0, 0, bw - 1, bh - 1), fill=(base + 2) if base is not None else self.cv(170))
                d.fontmode = "1"     # dark text on the fill: no anti-aliased steps (they fall between palette colours)
                d.text((12, (bh - f.size) // 2 - 1), line, font=f, fill=0)
            else:
                d.rectangle((0, 0, bw - 1, bh - 1), outline=(base + 3) if base is not None else self.cv(190), width=3)
                if base is not None:
                    self._accent(im, (12, (bh - f.size) // 2 - 1), line, f, base)
                else:
                    d.text((12, (bh - f.size) // 2 - 1), line, font=f, fill=self.cv(200))
            self._banner_img = (key, im.point(self.canon) if self.canon else im)
        out.paste(self._banner_img[1], (self.m, self.m))

    def _paste_help(self, out: Image.Image) -> None:
        """The key list as a framed box over the scope's centre (a picture has no text layer to open)."""
        if not self._help:
            return
        key = (self._help, self.size)
        if self._help_img is None or self._help_img[0] != key:
            f = self.f_bar
            kw = max(f.getlength(k_) for k_, _ in self._help) + f.size * 2
            tw = max(f.getlength(t_) for _, t_ in self._help)
            lh = f.size + 8
            W, H = round(kw + tw) + 48, lh * (len(self._help) + 2) + 16
            W, H = min(W, self.SW - 8), min(H, self.SH - 8)
            im = Image.new("L", (W, H), 0)
            d = ImageDraw.Draw(im)
            d.rectangle((0, 0, W - 1, H - 1), outline=self.cv(150), width=2)
            self._accent(im, (24, 12), "KEYS", f, self.hl)
            for i, (k_, t_) in enumerate(self._help):
                y = 12 + lh * (i + 2)
                self._accent(im, (24, y), k_, f, self.hl)
                d.text((24 + kw, y), t_, font=f, fill=self.cv(170))
            self._help_img = (key, im.point(self.canon) if self.canon else im)
        im = self._help_img[1]
        out.paste(im, (self.ox + (self.SW - im.width) // 2, (self.SH - im.height) // 2))

    # ---- text and accents ------------------------------------------------------------------------------------------
    def _masks(self, text: str, font_) -> tuple[Image.Image, Image.Image, int, int]:
        """(text mask, halo mask, dx, dy) of a string, cached: the same callsigns come back at every update."""
        key = (text, id(font_))
        hit = self._mask_cache.get(key)
        if hit is None:
            l, t, r, b = font_.getbbox(text)
            pad = HALO + 1
            size = (int(r - l) + 2 * pad + 1, int(b - t) + 2 * pad + 1)
            m, h = Image.new("L", size, 0), Image.new("L", size, 0)
            xy = (pad - l, pad - t)
            ImageDraw.Draw(m).text(xy, text, font=font_, fill=255)
            ImageDraw.Draw(h).text(xy, text, font=font_, fill=255, stroke_width=HALO, stroke_fill=255)
            if len(self._mask_cache) > 600:
                self._mask_cache.clear()
            hit = self._mask_cache[key] = (m, h, int(l) - pad, int(t) - pad)
        return hit

    def _halo(self, im: Image.Image, xy, text: str, font_, anchor: str = "la") -> None:
        """Darken the pixels round a string (level 0) so the map does not cut into it."""
        if anchor != "la":
            return
        _, h, dx, dy = self._masks(text, font_)
        im.paste(0, (round(xy[0]) + dx, round(xy[1]) + dy), h)

    def _text(self, im: Image.Image, xy, text: str, font_, fill: int) -> None:
        """Plain text with a dark halo (cached masks)."""
        m, h, dx, dy = self._masks(text, font_)
        o = (round(xy[0]) + dx, round(xy[1]) + dy)
        im.paste(0, o, h)
        im.paste(fill, o, m)

    def _accent(self, im: Image.Image, xy, text: str, font_, base: int, anchor: str = "la", halo: bool = False) -> None:
        """Text in an accent colour: the anti-aliasing mask is cut to the accent's 4 levels. ``halo``: a dark outline
        first, so the map under the text does not cut into it."""
        xy = (round(xy[0]), round(xy[1]))      # whole pixels: a fractional start lost the glyphs' top row in the mask
        d = ImageDraw.Draw(im)
        if halo:
            self._halo(im, xy, text, font_, anchor)
        box = d.textbbox(xy, text, font=font_, anchor=anchor)
        box = (int(box[0]) - 1, int(box[1]) - 1, int(box[2]) + 2, int(box[3]) + 2)
        m = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
        ImageDraw.Draw(m).text((xy[0] - box[0], xy[1] - box[1]), text, font=font_, fill=255, anchor=anchor)
        im.paste(m.point([base + min(3, v // 64) for v in range(256)]), box[:2], m.point([255 if v >= 48 else 0 for v in range(256)]))

    def _hval(self, im: Image.Image, xy, text: str, font_, anchor: str = "la") -> None:
        """A value in a panel header: the accent on phosphor, light grey on the other looks."""
        if self.modern:
            ImageDraw.Draw(im).text(xy, text, font=font_, fill=self.cv(215), anchor=anchor)
        else:
            self._accent(im, xy, text, font_, AMBER, anchor)

    def _counts(self, p: Image.Image, x0: int, y: int, font_, step_k: float = 6.5) -> int:
        """Header counts of every page (CRIT n, WARN n, MUTED); returns the x after them."""
        crit, warn, muted, unknown = self.alert
        d = ImageDraw.Draw(p)
        x = x0
        step = round(font_.size * step_k)
        for nm, cnt, base in (("CRIT", crit, self.emc), ("WARN", warn, AMBER)):
            if cnt:
                self._accent(p, (x, y), f"{nm} {cnt}", font_, base)
            else:
                d.text((x, y), f"{nm} 0", font=font_, fill=self.cv(110))
            x += step
        if unknown:
            self._accent(p, (x, y), f"UNKN {unknown}", font_, AMBER)
            x += step
        if muted:
            self._accent(p, (x, y), "MUTED", font_, AMBER)
            x += round(font_.size * 5.5)
        return x

    def _hud(self, t: float) -> Image.Image:
        """Counts for the layout without a panel (the scope fills the picture)."""
        view = ""                                          # a zoomed or panned view: say so (no panel shows it)
        if self.view_range is not None or self.view_de or self.view_dn or self.follow:
            view = f"RANGE {to_dist(self.range_km, self.units):.0f} {dist_unit(self.units).upper()}  {self.view_text()}"
        key = ("hud", self.alert, self.no_data_since is not None, view, self.sel_callsign() if self.follow else "")
        if key == self._panel_key and self._panel:
            return self._panel
        self._panel_key = key
        fl, fs = self.f_list, self.f_small
        p = Image.new("L", (round(fl.size * 22), fl.size + 8 + (fs.size + 8 if view else 0)), 0)
        x = self._counts(p, 0, 2, fl)
        if view:
            self._accent(p, (0, fl.size + 10), view, fs, AMBER)
            x = max(x, round(fs.getlength(view)) + 4)
        p = p.crop((0, 0, max(1, min(p.width, x)), p.height))   # only the text: the black box must not cut the rim
        #                                                       or hide the edge labels of a square scope
        self._panel = p.point(self.canon) if self.canon else p
        return self._panel

    def _narrow_panel(self, t: float, shown: list) -> None:
        """The condensed panel of a square scope: two header lines (clock, TRK / RNG / FAR / MSG/S, counts), then the
        flight list in five columns (FLIGHT, TYPE, FL with a trend arrow, GS, distance), emergencies pinned at the
        top, the selected row highlighted, "N of M" and the map credit at the bottom."""
        lay = self.layout
        tick = int(t) if self.sweeping else int(t) // 60      # the clock: seconds on a sweeping scope, else minutes
        key = (tick, self.alert, self._gen, self.no_data_since, self._static_key, self.sweeping,
               tuple((tr.key, tr.coasting(t)) for tr, _ in shown), self.sel, self.follow, self.view_text())
        if key == self._panel_key and self._panel:
            return
        self._panel_key = key
        W, H = lay.box[2:]
        p = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(p)
        cv = self.cv
        fh, fs, fr, fc = self.pf_h, self.pf_s, self.pf_r, self.pf_c
        pad = max(8, round(fr.size * 0.7))
        x0, right = pad, W - pad
        d.line((0, 0, 0, H), fill=cv(46))                        # the edge to the scope
        y = max(6, round(fr.size * 0.7))
        d.text((x0, y), "ADS-B", font=fh, fill=cv(210))
        self._accent(p, (right, y), time.strftime("%H:%M:%SZ" if self.sweeping else "%H:%MZ", time.gmtime(t)), fh, self.hl, "ra")
        y += fh.size + round(fr.size * 0.6)
        far = max((math.hypot(h[0][1], h[0][2]) for _, h in shown), default=0.0)
        u = dist_unit(self.units).upper()
        mps = self.facts.get("messages_per_s")
        stats = (("TRK", f"{len(shown)}"), ("RNG", f"{to_dist(self.range_km, self.units):.0f}{u}"),
                 ("FAR", f"{to_dist(far, self.units):.0f}{u}"),
                 ("MSG/S", f"{mps:.0f}" if isinstance(mps, (int, float)) and not isinstance(mps, bool) else "-"))
        cw = (right - x0) / len(stats)
        for i, (k_, v) in enumerate(stats):
            d.text((x0 + i * cw, y), k_, font=fs, fill=cv(100))
            self._hval(p, (x0 + i * cw, y + fs.size + 2), v, fr)
        y += fs.size + fr.size + round(fr.size * 0.7)
        if self.no_data_since is not None:
            self._accent(p, (x0, y), f"NO DATA since {time.strftime('%H:%MZ', time.gmtime(self.no_data_since))}", fs, AMBER)
        else:
            self._counts(p, x0, y, fs, 4.6)
            if self.sweeping:
                d.text((right, y), f"SWEEP {self.period:.0f}s", font=fs, fill=cv(100), anchor="ra")
        y += fs.size + round(fr.size * 0.4)
        view = self.view_text()
        if view != "centred":                                    # a zoomed or panned view says so
            self._accent(p, (x0, y), "VIEW " + view, fs, self.hl)
            y += fs.size + round(fr.size * 0.4)
        foot = H - fc.size - round(fr.size * 0.6)                # the bottom line
        y += round(fr.size * 0.3)
        if lay.show_list:
            d.line((x0, y, right, y), fill=cv(46))
            y += round(fr.size * 0.5)
            cwd = fr.getlength("0")
            chip = round(fr.size * 0.4) + 2 if self.bands else 0      # a colour chip in front of every row
            xl = x0 + chip
            cols = (("FLIGHT", 0.0, "l"), ("TYPE", 8.4, "l"), ("FL" if self.units == "aviation" else "ALT", 17.0, "r"),
                    ("GS", 21.4, "r"), (u, 26.6, "r"))
            fit = min(1.0, (right - xl) / (26.8 * cwd))
            for name, c, al in cols:
                d.text((xl + c * cwd * fit, y), name, font=fs, fill=cv(115), anchor="la" if al == "l" else "ra")
            y += fs.size + round(fr.size * 0.4)
            lst = self._ordered(shown)
            step = fr.size + max(2, round(fr.size * 0.22))
            cap = max(1, int((foot - 4 - y) // step))                    # rows that fit
            off = 0
            npin = sum(1 for tr, _ in lst if tr.ac.emergency)       # emergency rows stay at the top, never scrolled away
            rest_cap = max(1, cap - npin)
            sel_i = next((i - npin for i, (tr, _) in enumerate(lst) if tr.key == self.sel and i >= npin), -1)
            if sel_i >= 0:                       # the list scrolls to keep the selected row visible
                off = min(self._list_off, max(0, len(lst) - npin - rest_cap))
                off = sel_i if sel_i < off else sel_i - rest_cap + 1 if sel_i >= off + rest_cap else off
            self._list_off = off
            self.list_rows = cap
            listed = 0
            rows: list[str] = []
            sel_col = self.sel_acc
            for tr, hits in lst[:npin] + lst[npin + off:]:
                if y + step > foot - 2:
                    break
                listed += 1
                rows.append(tr.key)
                ac = tr.ac
                _, e, n = hits[0]
                if ac.emergency:                 # a red bar, white text; in the night look a bright bar, dark text (#799)
                    d.rectangle((3, y - 1, W - 3, y + step - 2), fill=self.emc + (3 if self.night else 0))
                elif tr.key == self.sel:         # the selected row: a dim bar in the accent, text in its top level
                    d.rectangle((3, y - 1, W - 3, y + step - 2), fill=sel_col + 0)
                if ac.alt == ALT_GROUND:
                    alt = "GND"
                elif ac.alt == ALT_UNKNOWN:
                    alt = "-"
                else:
                    alt = f"{round(max(0, ac.alt if self.units == 'aviation' else ac.alt * FT_M) / 100):03d}"
                arrow = "" if alt in ("GND", "-") else "\u2191" if ac.vs > 250 else "\u2193" if ac.vs < -250 else ""
                third = (f"{ac.squawk:04d}" if ac.squawk in EMERGENCY_SQUAWKS else "EMRG") if ac.emergency \
                    else (sanitize(ac.type) or "-")
                vals = (sanitize(ac.callsign), third, alt + arrow, fmt_speed(ac.gs, self.units),
                        fmt_dist(math.hypot(e, n), self.units))
                dm = COAST_CEIL if tr.coasting(t) else 1.0
                if chip and not ac.emergency:
                    bd = self._band(ac)
                    cc = looks_mod.BAND0 + bd * 4 + 3 if bd is not None and dm >= 1.0 else cv(110)
                    d.rectangle((x0, y, x0 + chip - 3, y + step - 4), fill=cc)
                for (name, c, al), v in zip(cols, vals):
                    xy = (xl + c * cwd * fit, y)
                    anc = "la" if al == "l" else "ra"
                    if ac.emergency and self.night:  # white and the bar are the same red then: dark text (#799)
                        mode, d.fontmode = d.fontmode, "1"
                        d.text(xy, v, font=fr, fill=0, anchor=anc)
                        d.fontmode = mode
                    elif ac.emergency:
                        self._accent(p, xy, v, fr, WHITE, anc)
                    elif tr.key == self.sel:
                        self._accent(p, xy, v, fr, sel_col, anc)
                    elif ac.watched and name == cols[0][0]:     # the callsign column
                        self._accent(p, xy, v, fr, self.watch_acc, anc)
                    else:
                        d.text(xy, v, font=fr, fill=cv((185 if name != "TYPE" else 135) * dm), anchor=anc)
                y += step
            self._listed = rows
            count = f"{npin + off + 1}-{off + listed} of {len(lst)}" if off else f"{listed} of {len(lst)}"
            d.text((right, foot), count, font=fs, fill=cv(100), anchor="ra")
            room = right - x0 - fs.getlength(count) - fc.size
        else:
            room = right - x0
        att = self._attribution() if self.map_drawn else None   # the map credit, with or without the list
        if att == OSM_ATTRIBUTION and fc.getlength(att) > room:
            att = "\u00a9 OSM contributors"
        while att and fc.getlength(att) > room:
            att = att[:-1]
        if att:
            d.text((x0, foot + 1), att, font=fc, fill=cv(100))
        self._panel = p.point(self.canon) if self.canon else p

    def _draw_panel(self, t: float, shown: list) -> None:
        if self.square:
            return self._narrow_panel(t, shown)
        lay = self.layout
        tick = int(t) if self.sweeping else int(t) // 60      # the clock: seconds on a sweeping scope, else minutes
        key = (tick, self.alert, self._gen, self.no_data_since, self._static_key, self.sweeping,
               tuple(tr.key for tr, _ in shown), self.sel, self.follow)
        if key == self._panel_key and self._panel:
            return
        self._panel_key = key
        W, H = lay.box[2:]
        p = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(p)
        cv = self.cv
        fs, fl_, fh = self.f_small, self.f_list, self.f_hdr
        x0, right = 24, W - 24
        d.text((x0, 10), "ADS-B  PPI", font=fh, fill=cv(210))
        self._accent(p, (right, 10), time.strftime("%H:%M:%SZ" if self.sweeping else "%H:%MZ", time.gmtime(t)), fh, self.hl, "ra")
        hy = 10 + fh.size + 8
        self._counts(p, x0, hy, fl_)
        d.line((x0, hy + fl_.size + 10, right, hy + fl_.size + 10), fill=cv(70))
        y = hy + fl_.size + 20
        if self.no_data_since is not None:
            self._accent(p, (x0, y), f"NO DATA since {time.strftime('%H:%MZ', time.gmtime(self.no_data_since))}", fl_, AMBER)
            y += fl_.size + 12
        far = max((math.hypot(h[0][1], h[0][2]) for _, h in shown), default=0.0)
        u = dist_unit(self.units).upper()
        rng_v = to_dist(self.range_km, self.units)
        mps = self.facts.get("messages_per_s")
        rows = [("RANGE", f"{rng_v:.0f} {u}"), ("RINGS", f"{ring_text(rng_v / 4)} {u}"),
                ("SWEEP", f"{self.period:.0f} s {60 / self.period:.0f} RPM" if self.sweeping else "OFF"), ("TRACKS", f"{len(shown)}"),
                ("FARTHEST", f"{to_dist(far, self.units):.0f} {u}"),
                ("MSG/S", f"{mps:.0f}" if isinstance(mps, (int, float)) and not isinstance(mps, bool) else "-")]
        cw = (right - x0) // 3
        for i, (k_, v) in enumerate(rows):
            cxp = x0 + (i % 3) * cw
            cyp = y + (i // 3) * (fs.size + fl_.size + 14)
            d.text((cxp, cyp), k_, font=fs, fill=cv(100))
            self._hval(p, (cxp, cyp + fs.size + 3), v, fl_)
        y += 2 * (fs.size + fl_.size + 14) - 6
        d.text((x0, y), "VIEW", font=fs, fill=cv(100))
        self._hval(p, (x0 + round(fs.size * 3.6), y - 3), self.view_text(), fl_)
        y += fl_.size + 12
        if lay.show_list:
            d.line((x0, y - 4, right, y - 4), fill=cv(70))
            fr = (0, .20, .33, .46, .58, .70)
            wd = right - x0
            for f_, hname in zip(fr, ("FLIGHT", "TYPE", "ALT", "GS", "BRG", f"DIST {u}")):
                d.text((x0 + f_ * wd, y), hname, font=fs, fill=cv(115))
            hdr_y = y
            y += fs.size + 8
            lst = self._ordered(shown)
            fr_ = self.f_row
            step = fr_.size + self.row_pad
            foot = H - fr_.size - 12
            if self.bands:                       # the altitude colour key under the list (the round scope has no room)
                kh = self._key_geom(fs)[3]
                if self._key_geom(fs)[2] <= right - x0:
                    foot -= kh + 12
                    self._draw_key(d, x0, H - kh - 10, fs)
            cap = max(1, int((foot - y) // step) + 1)      # rows that fit
            off = 0
            npin = sum(1 for tr, _ in lst if tr.ac.emergency)       # emergency rows stay at the top, never scrolled away
            rest_cap = max(1, cap - npin)
            sel_i = next((i - npin for i, (tr, _) in enumerate(lst) if tr.key == self.sel and i >= npin), -1)
            if sel_i >= 0:                       # the list scrolls to keep the selected row visible
                off = min(self._list_off, max(0, len(lst) - npin - rest_cap))
                off = sel_i if sel_i < off else sel_i - rest_cap + 1 if sel_i >= off + rest_cap else off
            self._list_off = off
            self.list_rows = cap
            listed = 0
            rows: list[str] = []
            for tr, hits in lst[:npin] + lst[npin + off:]:
                if y > foot:
                    break
                listed += 1
                rows.append(tr.key)
                rev = tr.key == self.sel
                if rev:                          # the selected row in reverse
                    d.rectangle((x0 - 8, y - 2, right + 8, y + step - 3), fill=cv(200))
                ac = tr.ac
                _, e, n = hits[0]
                brg = math.degrees(math.atan2(e, n)) % 360
                vals = (sanitize(ac.callsign), sanitize(ac.type) or "-", fmt_alt(ac.alt, self.units), fmt_speed(ac.gs, self.units),
                        f"{brg:03.0f}", fmt_dist(math.hypot(e, n), self.units))
                extra = ((f"SQK {ac.squawk}" if ac.squawk in EMERGENCY_SQUAWKS else "EMRG"),) if ac.emergency else ()
                dm = COAST_CEIL if tr.coasting(t) else 1.0
                if self.bands and not ac.emergency:          # the colour chip of the altitude band
                    bd = self._band(ac)
                    d.rectangle((x0 - 14, y, x0 - 10, y + step - 4),
                                fill=looks_mod.BAND0 + bd * 4 + 3 if bd is not None and dm >= 1.0 else cv(110))
                for f_, v in zip(fr, vals + extra):
                    if rev:
                        d.text((x0 + f_ * wd, y), v, font=fr_, fill=0)
                    elif ac.emergency:
                        self._accent(p, (x0 + f_ * wd, y), v, fr_, self.emc)
                    elif ac.watched and f_ == fr[0]:           # the callsign column
                        self._accent(p, (x0 + f_ * wd, y), v, fr_, self.watch_acc)
                    else:
                        d.text((x0 + f_ * wd, y), v, font=fr_, fill=cv(185 * dm))
                y += step
            self._listed = rows
            count = f"{npin + off + 1}-{off + listed} of {len(lst)}" if off else f"{listed} of {len(lst)}"
            self._accent(p, (right, hdr_y - 1), count, fs, self.hl, "ra")
        self._panel = p.point(self.canon) if self.canon else p
