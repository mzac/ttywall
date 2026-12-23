"""Themes (docs/architecture.md 17.3): a palette of 16 colours, a role mapping and a line style.

Widgets draw with the 16 console colour slots (``render.widgets`` and ``plugins._common`` name them). A theme
changes what those slots look like, in two ways that can be combined:

* the **palette**: sent to the framebuffer console once at attach (``ESC ] P``; OSC 4 on xterm), so the slots
  themselves change colour and a repaint follows;
* the **roles**: ``roles: {crit: 3}`` makes every slot a widget uses for "crit" (red, bright red) draw with palette
  entry 3 instead. The roles are the closed list ``ROLE_SLOTS``; a role left out keeps its own slots.

The line style is ``default`` (single boxes, double for a flashing alert), ``single`` (never double) or ``ascii``
(the 7-bit glyph set, also for terminals without box drawing).

A theme is pure data: ``Theme`` is frozen and hashable, so a render cache can key on it. Custom themes live in the
settings store (``themes`` objects); the built-in ones cannot be edited.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from ttywall.render import night
from ttywall.render.cells import Grid
from ttywall.render.term import ASCII_GLYPHS, DARK16_PALETTE, V_FLASH_A_BG, V_FLASH_B, VIRTUAL_DEFAULTS, TermProfile

# role -> the console colour slots widgets use for it (ANSI order, see render/widgets.py and plugins/_common.py)
ROLE_SLOTS: dict[str, tuple[int, ...]] = {
    "background": (0,),
    "text": (7,),
    "dim": (8,),
    "title": (15,),
    "crit": (1, 9),
    "ok": (2, 10),
    "warn": (3, 11),
    "info": (4, 6, 12, 14),
    "accent": (5, 13),
    # 17.3: slots above the console's 16 (render.term V_*); the default is today's colour, left out = unchanged
    "acked": (16,),  # the border of a box whose problems are all acknowledged
    "flash_a": (17,),  # flashing cells, phase A: text ...
    "flash_a_bg": (18,),  # ... and background
    "flash_b": (19,),  # phase B: text ...
    "flash_b_bg": (20,),  # ... and background
    "bar": (21,),  # the filled part of a bar (when the widget does not colour it by state)
    "bar_empty": (22,),  # the empty part of a bar
    "spark": (23,),  # sparklines (when the widget does not colour them by state)
    "fill": (24,),  # background inside a box whose appearance has fill: true (#535); palette entry 0-7, default = background
    # pixel roles (#319): true colours of the graph picture; no console slot, so only pixel boxes use them. A theme that
    # leaves one out keeps PIXEL_ROLE_DEFAULTS; one that sets it gives the palette entry (0-15) as the colour.
    "graph_down": (), "graph_up": (), "graph_latency": (), "graph_loss": (),
}
PIXEL_ROLE_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "graph_down": (64, 200, 255), "graph_up": (255, 176, 64), "graph_latency": (140, 220, 140), "graph_loss": (220, 60, 60)}
LINE_STYLES = ("default", "single", "ascii")
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
THEME_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")


def _visible(c: tuple[int, int, int], floor: float = 110.0) -> tuple[int, int, int]:
    """Blend ``c`` towards white until its luma is at least ``floor`` (the pictures have a black ground; a light theme's
    dark red would vanish on it). A colour that already shows is returned unchanged."""
    y = 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
    if y >= floor:
        return c
    k = (floor - y) / (255.0 - y)
    return tuple(round(v + (255 - v) * k) for v in c)  # type: ignore[return-value]


class ThemeError(ValueError):
    """A theme document that cannot be used (the message names the field, never echoes a long value)."""


@dataclass(frozen=True)
class Theme:
    id: str
    title: str
    palette: tuple[str, ...]  # 16 x rrggbb
    roles: tuple[tuple[str, int], ...] = ()
    lines: str = "default"
    builtin: bool = False
    appearance: tuple[tuple[str, Any], ...] = ()  # default box look: border, title, fill (#535)
    digest: str = field(default="", compare=False)

    def remap(self) -> tuple[int, ...]:
        table = list(range(16))
        for role, idx in self.roles:
            for slot in ROLE_SLOTS[role]:
                if slot < 16:
                    table[slot] = idx
        # the role slots: a role the theme sets is final; else today's colour, seen through the other roles
        table += [table[d] for d in VIRTUAL_DEFAULTS]
        for role, idx in self.roles:
            for slot in ROLE_SLOTS[role]:
                if slot >= 16:
                    table[slot] = idx
        return tuple(table)

    def pixel_colours(self) -> tuple[tuple[str, tuple[int, int, int]], ...]:
        """The RGB of the pixel roles this theme sets (the palette entry each names), for ``PixelEnv.colours``."""
        out = []
        for role, idx in self.roles:
            if role in PIXEL_ROLE_DEFAULTS:
                hx = self.palette[idx].lstrip("#")
                out.append((role, (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))))
        return tuple(out)

    def scene_colours(self) -> tuple[tuple[str, tuple[int, int, int]], ...]:
        """The accent colours the graphics scenes (radar, cameras, studio clock) take from this theme (#404): crit, warn, ok,
        info (the scenes' own blue), cyan, and, when the theme sets the flash roles, flash_hi / flash_lo (the border of a
        critical alert in its two phases). Each goes through the roles like the text cells and is lightened until it shows
        on the dark picture. Empty for the default look (no roles, the dark16 palette): the scenes keep their own colours."""
        if self.palette == DARK16_PALETTE and not self.roles:
            return ()
        remap = self.remap()

        def rgb(slot: int) -> tuple[int, int, int]:
            hx = self.palette[remap[slot]].lstrip("#")
            return _visible((int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)))
        # a colour the theme leaves as dark16 has it (same entry, not remapped) keeps the scene's own tuned colour,
        # so a theme that only sets e.g. `bar` does not change the pictures
        out = [(name, rgb(slot)) for name, slot in (("crit", 9), ("ok", 10), ("warn", 11), ("info", 12), ("cyan", 14))
               if self.palette[remap[slot]].lstrip("#").lower() != DARK16_PALETTE[slot]]
        set_ = {r for r, _ in self.roles}
        if "flash_a_bg" in set_:
            out.append(("flash_hi", rgb(V_FLASH_A_BG)))
        if "flash_b" in set_:
            out.append(("flash_lo", rgb(V_FLASH_B)))
        return tuple(out)

    @property
    def is_default_palette(self) -> bool:
        return self.palette == DARK16_PALETTE

    @property
    def key(self) -> tuple[str, str]:
        """What a render cache keys on: changes whenever any part of the theme changes."""
        return self.id, self.digest

    def doc(self) -> dict[str, Any]:
        d: dict[str, Any] = {"title": self.title, "palette": list(self.palette)}
        if self.roles:
            d["roles"] = dict(self.roles)
        if self.lines != "default":
            d["lines"] = self.lines
        if self.appearance:
            d["appearance"] = dict(self.appearance)
        return d


def _make(tid: str, title: str, palette: tuple[str, ...], roles: tuple[tuple[str, int], ...] = (),
          lines: str = "default", builtin: bool = False, appearance: tuple[tuple[str, Any], ...] = ()) -> Theme:
    raw = repr((palette, roles, lines, appearance) if appearance else (palette, roles, lines)).encode()
    return Theme(tid, title, palette, roles, lines, builtin, appearance, hashlib.sha1(raw).hexdigest()[:10])


def _mono(base: tuple[int, int, int]) -> tuple[str, ...]:
    """A one-colour look: every slot is the base colour at a brightness. Severity is then carried by the words,
    the borders and intensity (bold = the bright half of the slots), which every widget supports (section 7)."""
    levels = (0.0, 0.40, 0.58, 0.62, 0.50, 0.55, 0.66, 0.80, 0.40, 1.0, 0.72, 0.92, 0.78, 0.62, 0.70, 1.0)
    out = []
    for i, lv in enumerate(levels):
        out.append("".join(f"{min(255, round(c * lv)):02x}" for c in base))
    return tuple(out)


# #799: the red night palette: pure red (no green, no blue). Its dim slots sit much higher than in _mono (red has a
# quarter of white's luminance); slot 1 stays darker because white text lies on it while a critical box flashes
_RED_LEVELS = (0.0, 0.52, 0.70, 0.74, 0.64, 0.68, 0.78, 0.86, 0.66, 1.0, 0.80, 0.94, 0.86, 0.76, 0.82, 1.0)
_RED = tuple(f"{round(255 * lv):02x}0000" for lv in _RED_LEVELS)

_LIGHT = ("f4f1e8", "f0b4af", "1f7a3a", "8a5a00", "1f4fa3", "7a3a9a", "0e7080", "2a2e36",
          "6b7280", "c0261f", "17692f", "9a5b00", "1d4ed8", "8e44ad", "0f766e", "000000")
_CONTRAST = ("000000", "990000", "00cc00", "cc9900", "5555ff", "ff55ff", "00cccc", "ffffff",
             "bbbbbb", "ff3030", "40ff40", "ffff00", "55ccff", "ff77ff", "00ffff", "ffffff")
_COLOURBLIND = ("0b0e14", "7a3300", "0072b2", "c8a000", "3a6fd0", "cc79a7", "56b4e9", "b8bcc4",
                "4b5160", "ff8a3d", "56b4e9", "f0e442", "9ac8f0", "e0a0c8", "7fd0ff", "f0f2f5")

# 17.7 console look: near-black, green / orange / pink-red / cyan / purple / amber, dim grey labels. Severity keeps its
# slots (crit pink-red, warn amber, ok green); orange is the bright amber, so "high" reads between warn and crit.
_CONSOLE = ("06080b", "e5484d", "3fb950", "d29922", "3b82c4", "a371f7", "2cb5c6", "c4c9d0",
            "56606e", "ff6b81", "56d364", "ff9a3c", "58a6ff", "c297ff", "4fd8e8", "f4f6f8")

BUILTIN: dict[str, Theme] = {t.id: t for t in (
    _make("dark16", "Dark (default)", DARK16_PALETTE, builtin=True),
    _make("light16", "Light", _LIGHT, builtin=True),
    _make("high-contrast", "High contrast", _CONTRAST, builtin=True),
    _make("amber", "Amber monochrome", _mono((255, 176, 0)), (("acked", 3),), builtin=True),
    _make("green", "Green monochrome", _mono((51, 255, 102)), (("acked", 3),), builtin=True),
    _make("red", "Red monochrome (night)", _RED, (("acked", 3),), builtin=True),
    _make("colour-blind", "Colour-blind safe (blue and orange)", _COLOURBLIND, (("acked", 1),), builtin=True),
    _make("console", "Console (near-black, green and orange)", _CONSOLE, builtin=True),
)}
DEFAULT = BUILTIN["dark16"]


def for_saver(theme: Theme) -> Theme:
    """The theme whose colours a saver drawn in pixels gets (#89). Those are always drawn on black, where the dark text
    colours of a light theme cannot be seen: such a theme (background brighter than its bright text) gives way to the
    default one."""
    def luma(c: str) -> int:
        return 299 * int(c[0:2], 16) + 587 * int(c[2:4], 16) + 114 * int(c[4:6], 16)

    back, text = (theme.palette[theme.remap()[slot]].lstrip("#") for slot in (0, 15))
    return DEFAULT if luma(back) > luma(text) else theme


def for_look(theme: Theme, look: night.Look) -> Theme:
    """``theme`` as a display shows it with this night look and brightness (#799). Night red replaces the palette and
    roles with the ``red`` theme's (a light or custom palette would not stay readable, or dark); the line style and box
    appearance stay. Brightness scales whatever palette is left."""
    if not look.active:
        return theme
    palette, roles = (_RED, BUILTIN["red"].roles) if look.red else (theme.palette, theme.roles)
    k = look.brightness / 100
    scaled = tuple("".join(f"{round(int(c[i:i + 2], 16) * k):02x}" for i in (0, 2, 4)) for c in palette)
    return _make(theme.id, theme.title, scaled, roles, theme.lines, theme.builtin, theme.appearance)


def normalise_palette(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != 16:
        raise ThemeError("palette must be a list of exactly 16 colours (rrggbb)")
    out = []
    for i, c in enumerate(value):
        m = _HEX.match(c) if isinstance(c, str) else None
        if not m:
            raise ThemeError(f"palette[{i}] must be a colour such as #1a2b3c")
        out.append(m.group(1).lower())
    return tuple(out)


def validate_theme_doc(doc: Any) -> None:
    """Raise ``ThemeError`` unless ``doc`` is a usable custom theme."""
    theme_from_doc("x", doc)


# the foreground colours drawn inside a box: the fill role must differ from each (#535); accent (magenta) is not text
_FILL_FG: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("text", (7,)), ("dim", (8,)), ("title", (15,)), ("crit", (1, 9)), ("ok", (2, 10)), ("warn", (3, 11)),
    ("info", (4, 6, 12, 14)), ("acked", (16,)), ("bar", (21,)), ("bar_empty", (22,)), ("spark", (23,)),
)


def _theme_appearance(raw: Any) -> tuple[tuple[str, Any], ...]:
    from ttywall.render.appearance import DEFAULT_PROPS, check_appearance

    if raw is None:
        return ()
    bad = check_appearance(raw, "appearance", DEFAULT_PROPS)
    if bad:
        raise ThemeError(bad[0][1])
    return tuple(sorted(raw.items()))


def theme_from_doc(tid: str, doc: Any) -> Theme:
    if not isinstance(doc, Mapping):
        raise ThemeError("a theme is an object")
    extra = set(doc) - {"title", "palette", "roles", "lines", "appearance"}
    if extra:
        raise ThemeError("unknown theme field " + ", ".join(repr(str(k)[:30]) for k in sorted(extra, key=str)[:3]))
    palette = normalise_palette(doc.get("palette"))
    roles_in = doc.get("roles") or {}
    if not isinstance(roles_in, Mapping):
        raise ThemeError("roles must be an object")
    roles = []
    for role, idx in roles_in.items():
        if role not in ROLE_SLOTS:
            raise ThemeError(f"unknown role {str(role)[:30]!r} (roles: {', '.join(ROLE_SLOTS)})")
        if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx <= 15:
            raise ThemeError(f"role {role!r} must be a palette entry from 0 to 15")
        roles.append((role, idx))
    app = _theme_appearance(doc.get("appearance"))
    fill = dict(roles).get("fill")
    if fill is not None:
        if fill > 7:
            raise ThemeError("role 'fill' must be a palette entry from 0 to 7 (the console has 8 background colours)")
        rm = Theme(tid, "", palette, tuple(roles)).remap()
        clash = [name for name, slots in _FILL_FG if any(rm[s] == fill for s in slots)]
        if clash:
            raise ThemeError(f"role 'fill' must differ from the colours of {', '.join(clash)} (that text would vanish on it)")
    lines = doc.get("lines", "default")
    if lines not in LINE_STYLES:
        raise ThemeError("lines is one of: " + ", ".join(LINE_STYLES))
    title = doc.get("title", tid)
    if not isinstance(title, str):
        raise ThemeError("title must be text")
    return _make(tid, title[:80] or tid, palette, tuple(sorted(roles)), lines, appearance=app)


def resolve(name: str | None, customs: Mapping[str, Any] | None = None) -> Theme:
    """The theme called ``name``: a custom one wins over a built-in of the same name; unknown or broken names
    give the default (a theme must never stop a display from drawing)."""
    if name and customs and name in customs:
        try:
            return theme_from_doc(name, customs[name])
        except ThemeError:
            return DEFAULT
    return BUILTIN.get(name or "", DEFAULT)


def all_names(customs: Mapping[str, Any] | None = None) -> list[str]:
    return list(BUILTIN) + [k for k in (customs or {}) if k not in BUILTIN]


def apply_profile(profile: TermProfile, theme: Theme) -> TermProfile:
    """The profile a viewer renders with: the theme's palette and line style on the viewer's terminal type.

    An xterm profile only carries a palette when the theme differs from the default one (so a terminal window
    is left alone unless asked): ``attach`` and theme changes then set it with OSC 4. kmscon never gets a palette."""
    g = profile.glyphs
    if theme.lines == "ascii":
        g = ASCII_GLYPHS
    elif theme.lines == "single":
        g = dataclasses.replace(g, double=g.single)
    is_linux = profile.name.startswith("linux")
    palette = theme.palette if (is_linux or not theme.is_default_palette) else None
    if profile.name == "kmscon":
        palette = None  # kmscon has no palette escape: its own ``palette=`` setting holds the colours (#85)
    return dataclasses.replace(profile, palette=palette, glyphs=g, virtual=True, look=theme.appearance)


def recolour(grid: Grid, remap: tuple[int, ...]) -> Grid:
    """A copy of ``grid`` with fg and bg slots mapped through ``remap`` (the role mapping)."""
    out = grid.copy()
    table = bytes(remap) + bytes(range(len(remap), 256))
    out.fg = bytearray(out.fg.translate(table))
    out.bg = bytearray(out.bg.translate(table))
    return out


IDENTITY = tuple(range(16)) + VIRTUAL_DEFAULTS  # what a render without a theme means (the default theme's remap)


def resolve_virtual(grid: Grid) -> None:
    """Replace the role slots by their default colours in place (a render nobody recolours)."""
    table = bytes(range(16)) + bytes(VIRTUAL_DEFAULTS) + bytes(range(16 + len(VIRTUAL_DEFAULTS), 256))
    grid.fg = bytearray(grid.fg.translate(table))
    grid.bg = bytearray(grid.bg.translate(table))
