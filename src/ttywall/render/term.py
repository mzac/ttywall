"""Terminal profiles and glyph sets.

Two profiles: ``linux`` (the Raspberry Pi framebuffer console, 16 colours,
Terminus font) and ``xterm`` (a laptop terminal). Unknown ``TERM`` values get
the xterm profile with the ASCII glyph set (name ``xterm-ascii``).

Colours are ints 0-15 in ANSI order (0 black, 1 red, 2 green, 3 yellow/brown,
4 blue, 5 magenta, 6 cyan, 7 white/grey); 8-15 are the bright variants.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Sequence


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

    def box(self, style: str) -> BoxChars:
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


@dataclass(frozen=True)
class TermProfile:
    name: str
    colors: int = 16
    glyphs: GlyphSet = UNICODE_GLYPHS
    palette: Sequence[str] | None = None  # 16 rrggbb strings, or None

    def with_glyphs(self, glyphs: GlyphSet, name: str | None = None) -> "TermProfile":
        return replace(self, glyphs=glyphs, name=name or self.name)


LINUX = TermProfile(name="linux", colors=16, glyphs=LINUX_GLYPHS, palette=DARK16_PALETTE)
LINUX_BLOCKS = LINUX.with_glyphs(LINUX_BLOCKS_GLYPHS, name="linux-blocks")
XTERM = TermProfile(name="xterm", colors=16, glyphs=UNICODE_GLYPHS, palette=None)
XTERM_ASCII = XTERM.with_glyphs(ASCII_GLYPHS, name="xterm-ascii")

PROFILES: dict[str, TermProfile] = {"linux": LINUX, "xterm": XTERM}

_XTERMISH = ("xterm", "screen", "tmux", "rxvt", "alacritty", "kitty", "foot", "vt100", "vt220", "wezterm", "ghostty", "konsole", "gnome", "putty")  # fmt: skip


def profile_for_term(term: str | None, glyphs: str | None = None) -> TermProfile:
    """Pick a profile from a TERM string (or a profile name from a J frame) and, on the linux console, the glyph
    coverage the client reports (``blocks`` = its patched font)."""
    t = (term or "").strip().lower()
    if t == "linux" or t.startswith("linux-"):
        return LINUX_BLOCKS if glyphs == "blocks" else LINUX
    if t == "xterm-ascii":
        return XTERM_ASCII
    if t.startswith(_XTERMISH):
        return XTERM
    return XTERM_ASCII
