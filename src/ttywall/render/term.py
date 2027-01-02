"""Terminal profiles and glyph sets.

Profiles: ``linux`` (the Raspberry Pi framebuffer console, 16 colours,
Terminus font), ``xterm`` (a laptop terminal) and ``kmscon`` (the userspace
console: full Unicode, its own palette). Unknown ``TERM`` values get
the xterm profile with the ASCII glyph set (name ``xterm-ascii``).

Colours are ints 0-15 in ANSI order (0 black, 1 red, 2 green, 3 yellow/brown,
4 blue, 5 magenta, 6 cyan, 7 white/grey); 8-15 are the bright variants.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence


@dataclass(frozen=True)
class BoxChars:
    h: str
    v: str
    tl: str
    tr: str
    bl: str
    br: str


@dataclass(frozen=True)
class GlyphSet:
    single: BoxChars
    double: BoxChars
    dotted: BoxChars
    shades: str  # lightest to darkest, 5 chars, first is a space
    spark: str  # 8 (or fewer) levels, lowest to highest
    ellipsis: str = "…"
    bullet: str = "•"
    half_blocks: bool = False  # ▀ ▄ exist in the font (xterm, or the patched console font)
    # ← → ↑ ↓ exist: xterm, and the patched console font (the patch adds no arrows, but blocks are only reported for a
    # font with the CP437 leftover slots it reuses, a Uni* font that also has the CP437 arrows; not yet checked on a
    # device). The stock profile may run a Lat* font, so it keeps < > ^ v.
    arrows: bool = False
    # the junctions of the double lines (╠ ╣ ╦ ╩ ╬) match the lines. False for a console font the client gave double
    # lines but had no room for the junctions (#543): the big digits then use single lines
    double_joints: bool = True
    # per-box looks (#92): a profile whose font lacks the glyphs leaves them None and the box falls back to single
    heavy: BoxChars | None = None
    rounded: BoxChars | None = None
    dashed: BoxChars | None = None

    def box(self, style: str) -> BoxChars:
        if style == "ascii":
            return ASCII_GLYPHS.single
        if style in ("heavy", "rounded", "dashed"):
            return getattr(self, style) or self.single
        try:
            return {"single": self.single, "double": self.double, "dotted": self.dotted}[style]
        except KeyError:
            raise ValueError(f"unknown box style: {style!r}") from None


_SINGLE = BoxChars("─", "│", "┌", "┐", "└", "┘")
_DOUBLE = BoxChars("═", "║", "╔", "╗", "╚", "╝")

# Full Unicode set for xterm-like terminals.
UNICODE_GLYPHS = GlyphSet(
    single=_SINGLE,
    double=_DOUBLE,
    dotted=BoxChars("┄", "┆", "┌", "┐", "└", "┘"),
    shades=" ░▒▓█",
    spark="▁▂▃▄▅▆▇█",
    half_blocks=True,
    arrows=True,
    heavy=BoxChars("━", "┃", "┏", "┓", "┗", "┛"),
    rounded=BoxChars("─", "│", "╭", "╮", "╰", "╯"),
    dashed=BoxChars("╌", "╎", "┌", "┐", "└", "┘"),
)

# Linux console + a stock Terminus console font (Uni1/2/3, Lat*): measured on a Raspberry Pi (M0, Debian 13 fonts):
# box drawing, ░ ▒ █, · … • exist; ▓, the half blocks ▀ ▄ ▌ ▐ and the eighths ▁-▇ do NOT, and ╔ ═ ║ share the
# glyphs of ┌ ─ │. So bars use ░/█ and sparklines three shades.
LINUX_GLYPHS = GlyphSet(
    single=_SINGLE,
    double=_DOUBLE,
    dotted=BoxChars("·", "¦", "┌", "┐", "└", "┘"),
    shades=" ░▒▒█",
    spark="░▒█",
    ellipsis="…",
    bullet="•",
)

# Linux console with the font the client patched (client/ttywall-tty ``patch_font``: the block elements put into
# unused glyph slots); the client says so with ``glyphs: "blocks"`` in its J and S frames (docs/wire.md).
LINUX_BLOCKS_GLYPHS = GlyphSet(
    single=_SINGLE,
    double=_DOUBLE,
    dotted=BoxChars("·", "¦", "┌", "┐", "└", "┘"),
    shades=" ░▒▓█",
    spark="▁▂▃▄▅▆▇█",
    ellipsis="…",
    bullet="•",
    half_blocks=True,
    arrows=True,
    # #92: a stock Uni2 Terminus font draws these (and the double lines) like the single ones; the client's patch
    # gives them glyphs of their own (#543)
    rounded=BoxChars("─", "│", "╭", "╮", "╰", "╯"),
)

# Pure 7-bit fallback.
ASCII_GLYPHS = GlyphSet(
    single=BoxChars("-", "|", "+", "+", "+", "+"),
    double=BoxChars("=", "#", "#", "#", "#", "#"),
    dotted=BoxChars(".", ":", "+", "+", "+", "+"),
    shades=" .:*#",
    spark="_.-~^*",
    ellipsis="~",
    bullet="*",
)

# 16-entry dark palette (rrggbb) sent at attach on the linux console.
DARK16_PALETTE: tuple[str, ...] = (
    "0b0e14", "d0453f", "4fa860", "d9a441",
    "4a7fd0", "a566c4", "3fb0b8", "b8bcc4",
    "4b5160", "ff5f56", "6fd584", "ffc857",
    "6ea0ff", "c88cf0", "5fd4de", "f0f2f5",
)  # fmt: skip


# Theme role slots (17.3): widgets draw these for "acknowledged", the two flash phases, bars and sparklines.
# They sit above the 16 console slots; ``render_page`` resolves them to VIRTUAL_DEFAULTS (today's look) unless the
# profile is a theme's (``virtual``), in which case ``themes.recolour`` maps them through the theme's roles.
V_ACKED, V_FLASH_A, V_FLASH_A_BG, V_FLASH_B, V_FLASH_B_BG, V_BAR, V_BAR_EMPTY, V_SPARK, V_FILL = range(16, 25)
VIRTUAL_DEFAULTS = (9, 15, 1, 9, 0, 2, 8, 6, 0)


@dataclass(frozen=True)
class TermProfile:
    name: str
    colors: int = 16
    glyphs: GlyphSet = UNICODE_GLYPHS
    palette: Sequence[str] | None = None  # 16 rrggbb strings, or None
    look: tuple = ()  # the theme's default box appearance (border, title, fill; #535), see themes.Theme.appearance
    virtual: bool = False  # keep the theme role slots (V_*) in the grid: the caller recolours it (render/themes.py)

    def with_glyphs(self, glyphs: GlyphSet, name: str | None = None) -> "TermProfile":
        return replace(self, glyphs=glyphs, name=name or self.name)


LINUX = TermProfile(name="linux", colors=16, glyphs=LINUX_GLYPHS, palette=DARK16_PALETTE)
LINUX_BLOCKS = LINUX.with_glyphs(LINUX_BLOCKS_GLYPHS, name="linux-blocks")
XTERM = TermProfile(name="xterm", colors=16, glyphs=UNICODE_GLYPHS, palette=None)
XTERM_ASCII = XTERM.with_glyphs(ASCII_GLYPHS, name="xterm-ascii")
# kmscon (#85): full Unicode fonts, but libtsm has no palette escape (OSC 4/104, ``ESC ] P``): colours come from the
# kmscon configuration (``palette=``), so no palette is sent. kmscon sets TERM=xterm-256color, so the client has to
# say ``--term kmscon`` (or ``term=kmscon`` in client.conf) to get this profile; it lays out like xterm.
KMSCON = XTERM.with_glyphs(UNICODE_GLYPHS, name="kmscon")

PROFILES: dict[str, TermProfile] = {"linux": LINUX, "xterm": XTERM, "kmscon": KMSCON}

_XTERMISH = ("xterm", "screen", "tmux", "rxvt", "alacritty", "kitty", "foot", "vt100", "vt220", "wezterm", "ghostty", "konsole", "gnome", "putty")  # fmt: skip


# border glyphs a client may add to its console font and reports (#543). rounded and double are drawn either way
# (without the glyphs they look single); joints says the double junctions are there too
BORDER_STYLES = ("heavy", "dashed", "rounded", "double", "joints")


def _linux_blocks(borders: object) -> TermProfile:
    """LINUX_BLOCKS plus the border styles the client reports. The name differs per set: render caches key on it."""
    got = [s for s in BORDER_STYLES if isinstance(borders, (list, tuple)) and s in borders]
    have = [s for s in ("heavy", "dashed") if s in got]
    changes: dict[str, Any] = {s: getattr(UNICODE_GLYPHS, s) for s in have}
    if "double" in got and "joints" not in got:
        changes["double_joints"] = False
        have.append("nojoints")
    if not changes:
        return LINUX_BLOCKS
    return LINUX.with_glyphs(replace(LINUX_BLOCKS_GLYPHS, **changes), name="+".join(["linux-blocks", *have]))


def profile_for_term(term: str | None, glyphs: str | None = None, borders: object = None) -> TermProfile:
    """Pick a profile from a TERM string (or a profile name from a J frame) and, on the linux console, the glyph
    coverage the client reports (``blocks`` = its patched font, ``borders`` = heavy/dashed glyphs in it)."""
    t = (term or "").strip().lower()
    if t == "linux" or t.startswith("linux-"):
        return _linux_blocks(borders) if glyphs == "blocks" else LINUX
    if t == "kmscon":
        return KMSCON
    if t == "xterm-ascii":
        return XTERM_ASCII
    if t.startswith(_XTERMISH):
        return XTERM
    return XTERM_ASCII
