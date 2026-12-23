"""Screensavers from outside this package (#89, docs/screensavers.md "Your own saver"): the small public contract
(``Screensaver``, ``SaverContext``, exported by ``ttywall.plugin_api``), discovery, and the guard around them.

A saver gets an area, a glyph set, a random number generator and a canvas, and nothing else: no store, secrets, source
data, display name or network handle. What it draws is checked: only glyphs of the profile and the 16 colours reach
the screen. A saver that raises, or is too slow, gives the display back to its dashboard. It is still code running
in the server, with the server's rights: install only what you trust, and a saver that never returns stops the server.
"""

from __future__ import annotations

import importlib.metadata
import logging
import random
import re
import time
from array import array
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Mapping

from ttywall.core import screensaver as ss
from ttywall.render import savers
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import ASCII_GLYPHS, GlyphSet

log = logging.getLogger("ttywall.savers")

ENTRY_POINT_GROUP = "ttywall.screensavers"
API_MAJOR = 1
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,23}")
# seconds one frame (the slowest step and the draw) may take, three frames in a row; one frame over HARD ends it at once
BUDGET, HEAVY_BUDGET, HARD, STRIKES = 0.05, 0.1, 1.0, 3


@dataclass(frozen=True)
class SaverContext:
    """All a screensaver is told."""

    cols: int
    rows: int  # the area of the saver; at least 40x8 on a display (the status line is not part of it)
    glyphs: GlyphSet  # what the display's font has: shades, box characters, bullet, half_blocks
    ascii: bool  # a 7-bit terminal: printable ASCII only
    rng: random.Random  # seeded: use only this, so a seed gives the same frames
    density: float  # 0.2-1.0: below 1 the display's byte budget is small, draw less
    options: Mapping[str, Any] = field(default_factory=dict)  # options_schema: the defaults and what is set (API 1.17)


class Screensaver:
    """Base class of an external screensaver (plugin API 1.16). ``name`` (lowercase letters, digits, ``_``) is shown
    and configured as ``x-<name>``. One instance per display: ``start`` once, then ``step`` (one fixed tick, no clock,
    no I/O) and ``draw`` (paint the whole current state: the canvas is empty each time). Colours are the console's
    0-15, the display's theme remaps them; keep red (1, 9) out, red means a problem."""

    api: int = 0  # set ``api = 1``
    name: str = ""
    title: str = ""
    heavy: bool = False  # costs a lot of bandwidth: "random" only picks it with allow_heavy
    # its options (API 1.17): {"type": "object", "properties": {name: {"type": "string"|"integer"|"number"|"boolean",
    # "title", "description", "default", "enum", "minimum", "maximum", "maxLength"}}}. The web form is made from it, a
    # display keeps the values, ``ctx.options`` carries them. Not for secrets.
    options_schema: dict = {}

    def start(self, ctx: SaverContext) -> None:
        pass

    def step(self) -> None:
        pass

    def draw(self, canvas: Canvas) -> None:
        raise NotImplementedError


class SaverTooSlow(RuntimeError):
    pass


@lru_cache(maxsize=16)
def allowed_codepoints(glyphs: GlyphSet) -> frozenset[int]:
    ok = {chr(c) for c in range(32, 127)}
    if glyphs != ASCII_GLYPHS:
        ok |= {chr(c) for c in range(0xA1, 0x100) if c != 0xAD}
        for box in (glyphs.single, glyphs.double, glyphs.dotted):
            ok |= {box.h, box.v, box.tl, box.tr, box.bl, box.br}
        ok |= set(glyphs.shades) | set(glyphs.spark) | {glyphs.bullet, glyphs.ellipsis}
        if glyphs.half_blocks:
            ok |= set("\u2580\u2584\u2588\u258c\u2590")
    return frozenset(map(ord, ok))


_COLOURS = bytes(i & 15 for i in range(256))
_BOLD = bytes(i & 1 for i in range(256))


class _External(savers.Saver):
    """An external ``Screensaver`` as the server drives a built-in one."""

    fills = False

    def __init__(self, cls: type[Screensaver], style: str, *args: Any, options: Mapping[str, Any] | None = None) -> None:
        self.cls, self.name = cls, style
        self.options = dict(options) if options is not None else ss.option_values(style)[0]
        self.heavy = bool(cls.heavy)
        self._slowest, self._strikes = 0.0, 0
        super().__init__(*args)

    def _timed(self, fn: Any, *args: Any) -> float:
        t0 = time.perf_counter()
        try:
            fn(*args)
        except SystemExit as e:  # must not end the server
            raise RuntimeError(f"screensaver {self.name} called exit({e.code!r})") from e
        spent = time.perf_counter() - t0
        if spent > HARD:
            raise SaverTooSlow(f"screensaver {self.name} took {spent:.1f} s")
        return spent

    def start(self) -> None:
        ctx = SaverContext(self.cols, self.rows, self.glyphs, self.ascii, self.rng, self.density, dict(self.options))

        def begin() -> None:
            self.inner = self.cls()
            self.inner.start(ctx)

        self._timed(begin)

    def step(self) -> None:
        super().step()
        self._slowest = max(self._slowest, self._timed(self.inner.step))

    def draw(self, grid: Grid, top: int = 0) -> None:
        own = Grid(self.cols, self.rows)
        spent = self._slowest + self._timed(self.inner.draw, Canvas(own, glyphs=self.glyphs))
        self._slowest = 0.0
        self._strikes = self._strikes + 1 if spent > (HEAVY_BUDGET if self.heavy else BUDGET) else 0
        if self._strikes >= STRIKES:
            raise SaverTooSlow(f"screensaver {self.name} took more than its time {STRIKES} frames in a row ({spent * 1000:.0f} ms)")
        n = self.cols
        if any(len(a) != n * self.rows for a in (own.cp, own.fg, own.bg, own.attrs)) or grid.cols < n:
            raise ValueError(f"screensaver {self.name} changed the size of its canvas")
        ok = allowed_codepoints(self.glyphs)
        if not set(own.cp) <= ok:
            own.cp = array("I", [c if c in ok else ord("?") for c in own.cp])
        for y in range(min(self.rows, grid.rows - top)):
            a, b = (top + y) * grid.cols, y * n
            grid.cp[a:a + n] = own.cp[b:b + n]
            grid.fg[a:a + n] = own.fg[b:b + n].translate(_COLOURS)
            grid.bg[a:a + n] = own.bg[b:b + n].translate(_COLOURS)
            grid.attrs[a:a + n] = own.attrs[b:b + n].translate(_BOLD)


def register(cls: type[Screensaver], origin: str) -> str | None:
    """Make a saver available as ``x-<name>``; the style name, or None when it is refused (logged). Later wins."""
    name = getattr(cls, "name", "")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        log.error("screensaver %r of %s refused: the name is 1-24 of a-z, 0-9, _ and starts with a letter", name, origin)
        return None
    if getattr(cls, "api", None) != API_MAJOR:
        log.error("screensaver %r of %s refused: written for screensaver API %r, this server provides %d",
                  name, origin, getattr(cls, "api", None), API_MAJOR)
        return None
    schema = getattr(cls, "options_schema", {})
    why = ss.check_options_schema(schema)
    if why:
        log.error("screensaver %r of %s refused: %s", name, origin, why)
        return None
    style = f"x-{name}"
    title = "".join(c for c in str(cls.title or name) if c.isprintable())[:40]
    if cls.heavy:
        title += " (heavy)"

    def factory(*args: Any, options: Mapping[str, Any] | None = None) -> _External:
        return _External(cls, style, *args, options=options)

    factory.heavy = bool(cls.heavy)  # type: ignore[attr-defined]
    savers.EXTERNAL[style] = factory
    ss.add_installed(style, title, schema)
    log.info("screensaver %s loaded from %s", style, origin)
    return style


def unregister(style: str) -> None:
    savers.EXTERNAL.pop(style, None)
    ss.remove_installed(style)


def load_entry_points() -> None:
    for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        try:
            cls = ep.load()
            if isinstance(cls, type) and issubclass(cls, Screensaver):
                register(cls, "entry point")
            else:
                log.error("screensaver entry point %s is not a Screensaver class", ep.name)
        except Exception as e:  # noqa: BLE001
            log.error("screensaver entry point %s failed to load: %s", ep.name, e)


def register_module(mod: Any, origin: str) -> None:
    """The ``Screensaver`` classes defined in a file of a plugin directory."""
    for obj in vars(mod).values():
        if (isinstance(obj, type) and issubclass(obj, Screensaver) and obj is not Screensaver
                and obj.__module__ == mod.__name__ and obj.name):
            try:
                register(obj, origin)
            except Exception as e:  # noqa: BLE001
                log.error("screensaver %s of %s failed to load: %s", obj.__name__, origin, e)
