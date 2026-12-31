"""Shared parts of the full-screen source pages (#742-#746, docs/design/new-graphics.md): the state marks (colour +
shape + word), badges, cards, the page header and footer, and ``PageScene``, the base of such a scene. Drawn with the
weather pages' canvas (``wxcanvas``) so the pages are one family. Coordinates are reference units (a full page is
1920 x 1080). Pillow only, no I/O.

The rules for a page (sizes, colours, states, words): docs/design/style-guide.md.

State is named by a level: ``"ok"``, ``"info"``, ``"warn"``, ``"crit"``, ``"unknown"`` (``Severity.label``).

A new page: subclass ``PageScene``, implement ``model(view, t)`` (a hashable value of everything the picture shows:
the picture is drawn again only when it changes) and ``draw(c, model)``; register the scene in ``core/pagescenes.py``
and ``gfx.make_scene``. A page whose cards change at different times subclasses ``PartsScene`` and implements
``parts(model)`` instead of ``draw``."""
from __future__ import annotations

import logging
import math
from typing import Any, Callable, Hashable, Iterable, Sequence

from PIL import Image, ImageDraw

from ttywall.core.credit import credit_of
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.scene import font, scene_colours

log = logging.getLogger(__name__)
RGB = tuple[int, int, int]

INK: RGB = (18, 10, 6)              # text on a coloured pill
CYAN: RGB = (96, 196, 255)          # info
LEVELS = ("ok", "info", "warn", "unknown", "crit")          # lowest first, as Severity
LEVEL_COLOURS: dict[str, RGB] = {"ok": wx.GOOD, "info": CYAN, "warn": wx.AMBER, "crit": wx.RED, "unknown": wx.UNKNOWN}
MIN_W, MIN_H = 480, 270             # below this a full page is not readable: a notice instead


def level_colour(level: str) -> RGB:
    return LEVEL_COLOURS.get(level, wx.UNKNOWN)


def worst(levels: Iterable[str]) -> str:
    return max(levels, key=LEVELS.index, default="ok")


def canvas(w: int, h: int, scale: float) -> wx.C:
    """A canvas for a ``w`` x ``h`` pixel picture in reference units of ``scale`` pixels each, supersampled; reduce it
    with ``c.done(w, h)``."""
    ss = 3 if scale <= 1.01 else 2
    return wx.C(scale=scale * ss / wx.SS, size=(w / scale, h / scale), bg=wx.BG)


# ---------------------------------------------------------------- text helpers
def fit(c: wx.C, s: str, size: float, room: float, bold: bool = False) -> str:
    """``s`` cut to the measured width ``room`` with an ellipsis (``""`` when not even one letter fits)."""
    if c.tw(s, size, bold) <= room:
        return s
    n = min(len(s), max(1, int(room / max(1e-6, size) * 4) + 2))      # text from a source can be long
    s = s[:n]
    while s and c.tw(s.rstrip() + "…", size, bold) > room:
        s = s[:-1]
    return s.rstrip() + "…" if s else ""


def strike(c: wx.C, x: float, y: float, w: float, size: float, col: RGB) -> None:
    """Strike-through for text of ``size`` and width ``w`` whose baseline is ``y``."""
    c.line([(x - size * 0.08, y - size * 0.34), (x + w + size * 0.08, y - size * 0.34)], col,
           width=max(2, size * 0.075), round_cap=False)


# ---------------------------------------------------------------- line helpers
def dashed(c: wx.C, pts: Sequence, col: RGB, width: float = 1.5, dash: float = 8, gap: float = 6) -> None:
    """Dashed polyline through ``pts``."""
    carry, on = 0.0, True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 0:
            continue
        pos = 0.0
        while pos < seg:
            step = min((dash if on else gap) - carry, seg - pos)
            if on:
                a, b = pos / seg, (pos + step) / seg
                c.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], col,
                       width=width, round_cap=False)
            pos += step
            carry += step
            if carry >= (dash if on else gap) - 1e-9:
                carry, on = 0.0, not on


def arrow_head(c: wx.C, x: float, y: float, bearing: float, s: float, col: RGB) -> None:
    """Filled arrow head with its tip at (x, y), pointing along the compass bearing."""
    c.poly([(x, y), wx.pol(x, y, s, bearing + 154), wx.pol(x, y, s * 0.72, bearing + 180),
            wx.pol(x, y, s, bearing + 206)], col)


# ---------------------------------------------------------------- state marks: colour + shape + word
def sev_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, bg: RGB = wx.CARD, col: RGB | None = None) -> None:
    """State mark of diameter ``s``: ok = disc with a tick, info = disc with i, warn = triangle with !, crit = octagon
    with a cross, unknown = ring with ?. The shape alone tells the state."""
    col = col or level_colour(level)
    r = s / 2
    if level == "ok":
        c.circle(cx, cy, r, fill=col)
        c.line([(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.12, cy + r * 0.36), (cx + r * 0.48, cy - r * 0.34)], INK,
               width=max(1.5, s * 0.13))
    elif level == "warn":
        c.poly([(cx, cy - r * 1.02), (cx - r * 1.08, cy + r * 0.86), (cx + r * 1.08, cy + r * 0.86)], col)
        c.line([(cx, cy - r * 0.38), (cx, cy + r * 0.2)], INK, width=max(1.5, s * 0.13))
        c.circle(cx, cy + r * 0.56, max(1, s * 0.075), fill=INK)
    elif level == "crit":
        c.poly([wx.pol(cx, cy, r * 1.08, 22.5 + 45 * i) for i in range(8)], col)
        k = r * 0.42
        c.line([(cx - k, cy - k), (cx + k, cy + k)], INK, width=max(1.5, s * 0.14))
        c.line([(cx - k, cy + k), (cx + k, cy - k)], INK, width=max(1.5, s * 0.14))
    elif level == "info":
        c.circle(cx, cy, r, fill=col)
        c.line([(cx, cy - r * 0.05), (cx, cy + r * 0.5)], INK, width=max(1.5, s * 0.13))
        c.circle(cx, cy - r * 0.45, max(1, s * 0.08), fill=INK)
    else:
        c.circle(cx, cy, r, fill=bg, outline=col, width=max(1.5, s * 0.1))
        c.text(cx, cy + s * 0.02, "?", s * 0.62, col, anchor="mm", bold=True)


def handled_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, bg: RGB = wx.CARD) -> None:
    """A state that somebody has taken care of (acknowledged, in a downtime): the shape of ``sev_glyph`` as an outline,
    so it reads without colour. unknown is a ring with a bar (the filled mark of unknown is a ring already)."""
    k = wx.mix(level_colour(level), bg, 0.2)
    r = s / 2
    wd = max(1.5, s * 0.08)
    if level == "crit":
        c.poly([wx.pol(cx, cy, r * 1.08, 22.5 + 45 * i) for i in range(8)], bg, outline=k, width=wd)
        q = r * 0.36
        c.line([(cx - q, cy - q), (cx + q, cy + q)], k, width=wd)
        c.line([(cx - q, cy + q), (cx + q, cy - q)], k, width=wd)
    elif level == "warn":
        c.poly([(cx, cy - r * 1.02), (cx - r * 1.08, cy + r * 0.86), (cx + r * 1.08, cy + r * 0.86)], bg, outline=k,
               width=wd)
        c.line([(cx, cy - r * 0.3), (cx, cy + r * 0.25)], k, width=wd)
    else:
        c.circle(cx, cy, r, fill=bg, outline=k, width=wd)
        c.line([(cx - r * 0.45, cy), (cx + r * 0.45, cy)], k, width=wd)


def _pill_glyph(c: wx.C, cx: float, cy: float, s: float, level: str, col: RGB) -> None:
    """The mark in ink on a pill of colour ``col`` (shape only)."""
    r = s / 2
    wd = max(1.5, s * 0.14)
    if level == "ok":
        c.line([(cx - r * 0.6, cy + r * 0.05), (cx - r * 0.15, cy + r * 0.5), (cx + r * 0.65, cy - r * 0.45)], INK,
               width=wd)
    elif level == "warn":
        c.poly([(cx, cy - r), (cx - r * 1.05, cy + r * 0.8), (cx + r * 1.05, cy + r * 0.8)], INK)
        c.line([(cx, cy - r * 0.35), (cx, cy + r * 0.15)], col, width=wd, round_cap=False)
        c.circle(cx, cy + r * 0.5, max(1, s * 0.07), fill=col)
    elif level == "crit":
        k = r * 0.62
        c.line([(cx - k, cy - k), (cx + k, cy + k)], INK, width=wd * 1.2)
        c.line([(cx - k, cy + k), (cx + k, cy - k)], INK, width=wd * 1.2)
    elif level == "info":
        c.line([(cx, cy - r * 0.05), (cx, cy + r * 0.6)], INK, width=wd)
        c.circle(cx, cy - r * 0.55, max(1, s * 0.09), fill=INK)
    else:
        c.text(cx, cy, "?", s * 0.9, INK, anchor="mm", bold=True)


def badge_width(c: wx.C, text: str, size: float = 16) -> float:
    return c.tw(text.upper(), size, True) + size * 1.05 + size * 1.5


def badge(c: wx.C, x: float, y: float, level: str, text: str, size: float = 16, anchor: str = "l",
          solid: bool = True, bg: RGB = wx.CARD) -> float:
    """Pill with the state mark and a word; ``y`` = vertical centre, ``anchor`` l|r|m. Returns its width."""
    col = level_colour(level)
    h = size * 1.75
    g = size * 1.05
    w = badge_width(c, text, size)
    if anchor == "r":
        x -= w
    elif anchor == "m":
        x -= w / 2
    if solid:
        c.rect(x, y - h / 2, w, h, col, r=h / 2)
        _pill_glyph(c, x + size * 0.55 + g / 2, y, g, level, col)
        c.text(x + size * 0.85 + g, y, text.upper(), size, INK, anchor="lm", bold=True)
    else:
        c.rect(x, y - h / 2, w, h, wx.mix(col, bg, 0.82), r=h / 2, outline=wx.mix(col, bg, 0.35), width=1.5)
        sev_glyph(c, x + size * 0.55 + g / 2, y, g, level, bg)
        c.text(x + size * 0.85 + g, y, text.upper(), size, col, anchor="lm", bold=True)
    return w


# ---------------------------------------------------------------- page furniture
def card(c: wx.C, x: float, y: float, w: float, h: float, label: str | None = None, note: str | None = None,
         level: str = "ok", r: float = 14) -> None:
    """A card with a caps label (top left) and a dim note (top right); warn, crit and unknown tint the edge."""
    edge = {"warn": wx.mix(wx.AMBER, wx.CARD, 0.45), "crit": wx.mix(wx.RED, wx.CARD, 0.35),
            "unknown": wx.mix(wx.UNKNOWN, wx.CARD, 0.3)}.get(level)
    c.rect(x, y, w, h, wx.CARD, r=r, outline=edge or wx.CARD_EDGE, width=2 if edge else 1)
    if label:
        c.caps(x + 22, y + 32, label, 15)
    if note:
        c.caps(x + w - 20, y + 32, note, 13, wx.DIM, anchor="r", bold=False)


def header(c: wx.C, title: str, clock: str, weekday: str, date: str, *, live: bool = True, live_word: str = "",
           info: str = "", strip: str = "", alarms: Sequence[tuple[str, str]] = (), quiet: str = "no alarms") -> None:
    """The header of a page: title, live dot, source line, the clock at the right; below it one strip with the page's
    one-line summary (mono) and the alarm pills ``(level, text)`` at its right end."""
    y = 54
    c.text(1888, y + 2, clock, 56, wx.TXT, anchor="rs")
    cw = c.tw(clock, 56)
    c.text(1888 - cw - 20, y - 22, weekday, 19, wx.SOFT, anchor="rs")
    c.text(1888 - cw - 20, y + 2, date, 19, wx.LABEL, anchor="rs")
    right = 1888 - cw - 20 - max(c.tw(weekday, 19), c.tw(date, 19)) - 24
    title = fit(c, title, 40, 700, True)
    c.text(32, y, title, 40, wx.TXT, bold=True)
    x = 32 + c.tw(title, 40, True) + 20
    lc = wx.LIVE if live else wx.UNKNOWN
    c.circle(x + 7, y - 14, 7, fill=lc)
    if not live:
        c.circle(x + 7, y - 14, 3.5, fill=wx.BG)
    wl = c.caps(x + 22, y - 7, live_word or ("Live" if live else "Stale"), 16, lc)
    if info:
        c.text(x + 22 + wl + 18, y - 6, fit(c, info, 18, right - (x + 22 + wl + 18)), 18, wx.LABEL)
    y2 = 96
    c.rect(32, y2 - 24, 1856, 34, (15, 19, 27), r=8)
    xx = 1876.0
    shown = list(alarms)
    while shown and sum(badge_width(c, t, 14) + 10 for _, t in shown) > 1200:
        shown.pop()                                          # the list is worst first: the last one goes
    if shown:
        for level, text in reversed(shown):
            xx -= badge(c, xx, y2 - 7, level, text, 14, anchor="r") + 10
    else:
        xx -= c.caps(1874, y2 - 1, quiet, 13, wx.DIM, anchor="r", bold=False) + 20
    if strip:
        s = strip[:400]
        room = xx - 46 - 20
        while s and c.mono_width(s, 18) > room:
            s = s[:-2].rstrip(" ·…") + "…" if len(s) > 2 else ""
        c.mono(46, y2, s, 18, wx.SOFT)


def footer(c: wx.C, text: str, y: float = 1064) -> None:
    """The footer line: the credit of the page's source (#805, ``PageScene.credit``) first, then the page's notes. A
    note that already names the credit is left as it is."""
    credit = getattr(c, "credit", None)
    if credit is not None and credit.text not in text:
        text = f"{credit.line}  ·  {text}"
    c.text(32, y, fit(c, text, 14, 1856), 14, wx.DIM)


# ---------------------------------------------------------------- the scene base
class PageScene:
    """Base of a full-screen source page. The 1920 x 1080 reference picture is scaled to the display (kept in
    proportion, centred, above the key bar) and drawn again only when ``model`` changes; the alert border, the banner,
    the help list and the key bar are laid over it as on the other scenes. Nothing moves."""

    truecolour = True
    night = False           # the red night look is on (#799): give series that differ by colour alone a second cue
    exact = True            # drawn, no camera noise: every changed pixel is sent (#774)

    def __init__(self, w: int, h: int, *, fmt: str = "rgb565", alerts: bool = True, tc: Sequence = (),
                 **_ignored: Any) -> None:
        self.size = (max(16, int(w)), max(16, int(h)))
        self.fmt = fmt
        self.alerts = bool(alerts)
        self.tc = scene_colours(tc)
        self.alert = (0, 0, False, 0)
        self.flash = False
        self.too_small = self.size[0] < MIN_W or self.size[1] < MIN_H
        self.builds = 0
        self._view: Any = None
        self._credit: Any = None
        self._banner: tuple = ()
        self._help: tuple | None = None
        self._hints: tuple = ((), "", "")
        self._base: Image.Image | None = None
        self._base_key: Any = None
        self._model: Any = None
        self._model_key: Any = None
        self._out: Image.Image | None = None
        self._out_key: Any = None

    # ---- the page's own part
    def model(self, view: Any, t: float) -> Hashable:
        raise NotImplementedError

    def draw(self, c: wx.C, model: Any) -> None:
        raise NotImplementedError

    def credit(self, view: Any) -> Any:
        """The ``core.credit.Credit`` the footer prints; None for a page that shows nothing of the credited data."""
        return None if view is None else credit_of(view.facts)

    # ---- inputs (called under the pump lock)
    def palette(self) -> bytes:
        return bytes(768)

    def set_data(self, view: Any) -> None:
        """The ``SourceView`` of the page's source (None: there is no such source)."""
        self._view = view
        self._model_key = None

    def set_alert(self, crit: int, warn: int, muted: bool = False, *, flash: bool = True, unknown: int = 0) -> None:
        self.alert = (int(crit), int(warn), bool(muted), int(unknown))
        self.flash = bool(flash)

    def set_hints(self, items: Any = (), note: str = "", message: str = "") -> None:
        self._hints = (tuple(items), str(note), str(message))

    def set_help(self, rows: Any = None) -> None:
        self._help = tuple(rows) if rows else None

    def set_banner(self, banner: tuple = ()) -> None:
        self._banner = tuple(banner) if banner else ()

    # ---- frames
    def _bar_height(self) -> int:
        h = self.size[1]
        fs = max(13, min(26, round(h / 40)))
        return round(fs * 1.75) + 6 + (max(2, h // 160) if self.alerts else 0)

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        pw, ph = max(1, round(wx.REF_W * s)), max(1, round(wx.REF_H * s))
        out = Image.new("RGB", self.size, wx.BG)
        try:
            c = canvas(pw, ph, s)
            c.credit = self._credit
            self.draw(c, model)
            out.paste(c.done(pw, ph), ((w - pw) // 2, (h - ph) // 2))
        except Exception:   # noqa: BLE001 a bug in a card must not stop the pump
            log.exception("page picture failed")
            ImageDraw.Draw(out).text((w // 2, h // 2), "page picture failed", font=font(max(12, h // 30), True),
                                     fill=wx.SOFT, anchor="mm")
        self.builds += 1
        return out

    def render(self, t: float) -> Image.Image:
        from ttywall.render.gfx.studioclock import ClockScene, dash_border   # its overlays (border, banner, help, key bar)

        if self.too_small:
            if self._out is None:
                img = Image.new("RGB", self.size, wx.BG)
                ImageDraw.Draw(img).text((self.size[0] // 2, self.size[1] // 2), "display too small",
                                         font=font(max(10, min(28, self.size[1] // 8)), True), fill=wx.SOFT, anchor="mm")
                self._out = img
            return self._out
        bar = self._bar_height() if any(self._hints) else 0
        if self._model_key != int(t):       # nothing on these pages is finer than a second; the pump asks 15 times a second
            self._model, self._model_key = self.model(self._view, t), int(t)
            self._credit = self.credit(self._view)
        model = self._model
        key = (model, bar, self._credit)
        if self._base is None or key != self._base_key:
            self._base, self._base_key = self._draw_base(model, bar), key
            self._out = None
        border = ClockScene._border_colour(self, t) if self.alerts else None  # type: ignore[arg-type]
        bkey = (self._banner[:5], int(t) % 2 if self._banner[3] else 0) if self._banner else None
        okey = (border, bkey, self._help, self._hints)
        if self._out is not None and okey == self._out_key:
            return self._out
        out = self._base.copy()
        w, h = self.size
        if border is not None:
            d = ImageDraw.Draw(out)
            for i in range(max(2, h // 160)):
                d.rectangle([i, i, w - 1 - i, h - 1 - i], outline=border)
            if self.night and not self.alert[0]:
                dash_border(d, self.size, max(2, h // 160))
        if bkey is not None:
            ClockScene._draw_banner(self, out, bkey[1])  # type: ignore[arg-type]
        if self._help:
            ClockScene._draw_help(self, out)  # type: ignore[arg-type]
        if any(self._hints):
            ClockScene._draw_hints(self, out)  # type: ignore[arg-type]
        self._out, self._out_key = out, okey
        return out


class PartsScene(PageScene):
    """A page made of parts that are drawn again only when their own values change."""

    def __init__(self, w: int, h: int, **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.drawn: dict[str, int] = {}             # how often each part was drawn
        self._parts: dict[str, tuple[Any, Image.Image]] = {}

    def parts(self, model: Any) -> list[tuple[str, tuple[int, int, int, int], Hashable, Callable[[wx.C], None]]]:
        """``(name, rectangle, key, draw)`` in reference units: a part is drawn again only when its key changes."""
        raise NotImplementedError

    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        ox = (w - max(1, round(wx.REF_W * s))) // 2
        oy = (h - max(1, round(wx.REF_H * s))) // 2
        ss = 3 if s <= 1.01 else 2
        out = Image.new("RGB", self.size, wx.BG)
        for name, rect, key, draw in self.parts(model):
            x, y, rw, rh = rect
            x0, y0, x1, y1 = round(x * s), round(y * s), round((x + rw) * s), round((y + rh) * s)
            hit = self._parts.get(name)
            full = (key, bar, self._credit)
            if hit is None or hit[0] != full:
                try:
                    c = wx.C(scale=s * ss / wx.SS, origin=(x, y), size=(rw, rh), bg=wx.BG)
                    c.credit = self._credit
                    draw(c)
                    hit = (full, c.done(max(1, x1 - x0), max(1, y1 - y0)))
                except Exception:   # noqa: BLE001 a bug in one card must not stop the pump
                    log.exception("page picture: the %s part failed", name)
                    hit = (full, Image.new("RGB", (max(1, x1 - x0), max(1, y1 - y0)), wx.CARD))
                self._parts[name] = hit
                self.drawn[name] = self.drawn.get(name, 0) + 1
            out.paste(hit[1], (ox + x0, oy + y0))
        self.builds += 1
        return out
