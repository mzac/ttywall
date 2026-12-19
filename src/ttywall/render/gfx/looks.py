"""The looks of the radar scene (docs/plugins/adsb.md, "Looks"): ``atc`` (default), ``tracker`` and ``phosphor``.

Every look is one 256-entry palette, so the picture stays an indexed one (idx8z) and the display client needs
nothing new. ``phosphor`` is the original palette (240 ramp steps and 16 accents, ``palette.palette``). ``atc`` and
``tracker`` use

    0..207    a ramp from the scope's background to white in the look's tint: the map, rings, text greys and, because
              the ramp is monotonic, the anti-aliasing of text drawn in it
    208..239  eight altitude bands of four levels each (dim .. bright)
    240..255  the accents (amber, red, cyan, white; four levels each)

The scene's levels stay 0..239 (``Look.scale`` maps them onto the shorter ramp), so one set of drawing rules serves
all looks.
"""
from __future__ import annotations

from dataclasses import dataclass

from ttywall.render.gfx.palette import RAMP, palette as phosphor_palette

NAMES = ("atc", "tracker", "phosphor")
RAMP_FLAT = 208
BAND0 = 208                       # first of the 8 bands x 4 levels
LEVELS = (0.35, 0.55, 0.8, 1.0)   # the four levels of an accent or a band, dim .. bright

# altitude bands: (upper limit in feet, colour). Warm at low levels, cool at high ones (tar1090-like hues).
ALT_BANDS = ((1000, (255, 122, 26)), (5000, (255, 176, 0)), (10000, (242, 226, 27)), (18000, (143, 224, 60)),
             (26000, (47, 208, 138)), (34000, (44, 198, 232)), (40000, (91, 155, 255)), (10 ** 9, (192, 123, 255)))
ALT_LABELS_FT = ("1k", "5k", "10k", "FL180", "FL260", "FL340", "FL400", "FL400+")
ALT_LABELS_M = ("0.3", "1.5", "3", "5.5", "7.9", "10.4", "12.2", "12.2+")


def band_of(alt_ft: int) -> int:
    for i, (lim, _) in enumerate(ALT_BANDS):
        if alt_ft < lim:
            return i
    return len(ALT_BANDS) - 1


def hx(s: str) -> tuple[int, int, int]:
    s = s.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


@dataclass(frozen=True)
class Look:
    name: str
    flat: bool                                  # atc / tracker: 208-step ramp, bands, no sweep
    stops: tuple = ()                           # ramp stops (position 0..1, colour)
    accents: tuple = ()                         # amber, red, cyan, white
    hl: str = "amber"                           # header highlight accent: "amber" | "cyan"
    sel: str = "amber"                          # selected flight: "amber" | "cyan" | "white"
    data: str = "plain"                         # data block unless the page says otherwise: plain | atc | tracker
    colour_by: str = "none"                     # altitude colouring unless the page says otherwise
    symbol: str = "plane"                       # atc: the ATC square; else the plane icon
    outline: bool = False                       # the plane icon has a dark outline

    @property
    def ramp_n(self) -> int:
        return RAMP_FLAT if self.flat else RAMP

    @property
    def sweep(self) -> bool:
        return not self.flat

    def scale(self, v: float) -> int:
        """A level 0..239 as a ramp index."""
        if not self.flat:
            return int(v)
        return min(RAMP_FLAT - 1, max(0, int(v * (RAMP_FLAT - 1) / (RAMP - 1) + 0.5)))


_ATC = Look(
    "atc", True,
    stops=((0.0, hx("#0b1118")), (0.06, hx("#131b24")), (0.12, hx("#222c37")), (0.25, hx("#3d5a73")),
           (0.42, hx("#6a7c8f")), (0.73, hx("#aebbc7")), (0.92, hx("#dfe7ee")), (1.0, hx("#f6fafc"))),
    accents=(hx("#ffb020"), hx("#ff453a"), hx("#35d6ff"), hx("#f4f8fb")),
    hl="cyan", sel="cyan", data="atc", colour_by="none", symbol="atc")
_TRACKER = Look(
    "tracker", True,
    stops=((0.0, hx("#12161b")), (0.06, hx("#1c2025")), (0.12, hx("#2a2d31")), (0.25, hx("#47454a")),
           (0.42, hx("#78828c")), (0.73, hx("#c0c7ce")), (0.92, hx("#e8ecef")), (1.0, hx("#ffffff"))),
    accents=(hx("#ffb020"), hx("#ff453a"), hx("#35d6ff"), hx("#ffffff")),
    hl="amber", sel="white", data="tracker", colour_by="altitude", symbol="plane", outline=True)
_PHOSPHOR = Look("phosphor", False)
LOOKS = {"atc": _ATC, "tracker": _TRACKER, "phosphor": _PHOSPHOR}


def get(name: str | None) -> Look:
    if name not in LOOKS:
        if name is None:
            return _ATC
        raise ValueError(f"unknown look {name!r}")
    return LOOKS[name]


def _ramp(stops: tuple, n: int) -> bytes:
    out = bytearray()
    for i in range(n):
        p = i / (n - 1)
        for j in range(1, len(stops)):
            if p <= stops[j][0] or j == len(stops) - 1:
                p0, c0 = stops[j - 1]
                p1, c1 = stops[j]
                f = min(1.0, max(0.0, (p - p0) / (p1 - p0)))
                out += bytes(round(c0[c] + (c1[c] - c0[c]) * f) for c in range(3))
                break
    return bytes(out)


def palette(look: Look, kind: str = "p7") -> bytes:
    """768 bytes RGB for ``look`` (``kind``, the phosphor tint, only matters for ``phosphor``)."""
    if not look.flat:
        return phosphor_palette(kind)
    pal = bytearray(_ramp(look.stops, RAMP_FLAT))
    for _, col in ALT_BANDS:
        for lv in LEVELS:
            pal += bytes(round(c * lv) for c in col)
    for base in look.accents:
        for lv in LEVELS:
            pal += bytes(round(c * lv) for c in base)
    assert len(pal) == 768
    return bytes(pal)


def themed(pal: bytes, tc: object = ()) -> bytes:
    """``pal`` with the accent entries (240..255) a theme replaces (#404, ``Theme.scene_colours``): amber -> warn,
    red -> crit, cyan -> cyan, four levels each. Empty ``tc`` (the default look) returns ``pal`` itself."""
    cols = dict(tc or ())
    if not cols:
        return pal
    out = bytearray(pal)
    for i, name in enumerate(("warn", "crit", "cyan")):     # AMBER, RED, CYAN (palette.py), WHITE stays
        if name in cols:
            for j, lv in enumerate(LEVELS):
                o = 3 * (RAMP + 4 * i + j)
                out[o:o + 3] = bytes(round(c * lv) for c in cols[name])
    return bytes(out)
