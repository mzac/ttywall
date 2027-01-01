"""The museum page (scene ``museum``, #816; docs/plugins/museum.md): one work of a ``museum`` source in a frame on a
dark wall. A work wider than 1.2:1 has its label below, any other has it beside; the work keeps its proportions and is
not cropped (option ``fit: fill`` crops). The caption belongs to the picture on the screen: while the next one is being
fetched the one before stays with its own words. The pictures come from the ``PhotoHub`` (``picture_set``, memory
only) and are scaled once per size. Pillow only, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Hashable

from PIL import Image

from ttywall.core.state import SourceState
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.picture import scaled
from ttywall.render.transitmodel import zone

WALL = (13, 14, 17)                  # the approved mockup: a little warmer than the pages' background
GOLD, GOLD_HI, GOLD_LO, LINER = (138, 110, 62), (188, 158, 98), (84, 64, 34), (24, 20, 16)
SHADOW = (7, 8, 10)
WIDE = 1.2                           # wider than this: the label below the work, else beside it
FRAME = 20
LABEL_X = 1130
PLACEHOLDER = "placeholder"          # the page editor's preview hands out a drawn picture with this id


@dataclass(frozen=True)
class Model:
    note: str                        # what to say instead of a picture ("" when there is one)
    picture: str                     # the shown photo's id
    size: tuple[int, int]            # of the shown picture
    title: str
    artist: str
    date: str
    medium: str
    museum: str
    clock: str
    next_at: str
    down: bool
    since: str
    alert: tuple[int, int, bool, int]     # critical, warning, muted, unknown: part of the picture ("all well")


def place(iw: int, ih: int, fit: str) -> tuple[bool, float, float, float, float]:
    """``(wide, x, y, width, height)`` of a picture of iw x ih, in reference units."""
    wide = iw > ih * WIDE
    if wide:
        if fit == "fill":
            return True, 300, 38, 1320, 880
        k = min(1640 / iw, 880 / ih)
        return True, (1920 - iw * k) / 2, 38 + (880 - ih * k) / 2, iw * k, ih * k
    if fit == "fill":
        return False, 300, 62, 690, 920
    k = min(760 / iw, 920 / ih)
    return False, 300 + (690 - iw * k) / 2, 62 + (920 - ih * k) / 2, iw * k, ih * k


def wrap(c: wx.C, text: str, size: float, room: float, lines: int) -> list[str]:
    """``text`` in at most ``lines`` bold lines of ``room``; the last one gets an ellipsis."""
    out: list[str] = []
    words = text.split()
    while words and len(out) < lines - 1:
        n = 1
        while n < len(words) and c.tw(" ".join(words[:n + 1]), size, True) <= room:
            n += 1
        if n == len(words):
            break
        out.append(P.fit(c, " ".join(words[:n]), size, room, True))
        words = words[n:]
    if words:
        out.append(P.fit(c, " ".join(words), size, room, True))
    return out


class MuseumScene(P.PageScene):
    def __init__(self, w: int, h: int, *, source: str = "", fit: str = "fit", tz: str = "UTC",
                 hour_format: str = "24h", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.fit = str(source), fit
        self.tz, self.hour_format = zone(tz), hour_format
        self.state: Any = None
        self.scalings = 0                    # how often a picture was scaled (once per picture and size)
        self._image: Any = None
        self._words: dict[str, tuple[str, ...]] = {}      # photo id -> caption, of the last few
        self._scaled: tuple[Any, Image.Image] | None = None

    def set_pictures(self, state: Any) -> None:
        """The hub's ``PictureState`` (None: there is no such source)."""
        self.state = state
        self._model_key = None

    def _when(self, epoch: float) -> str:
        try:
            return P.clock_label(datetime.fromtimestamp(epoch, self.tz), self.hour_format)
        except (ValueError, OverflowError, OSError, TypeError):
            return ""

    def model(self, view: Any, t: float) -> Hashable:
        s = self.state
        facts = view.facts if view is not None else {}
        image = None if s is None else s.image
        shown = None if s is None else s.shown
        self._image = image
        note, picture, size = "", "", (0, 0)
        words = ("", "", "", "", "")
        if view is None or s is None:
            note = "Source not found"
        elif image is None or shown is None:
            failed = s.error or view.status.state is SourceState.FAILED
            note = "The picture cannot be read" if failed else "Waiting for a work"
        else:
            picture, size = shown.id, image.size
            if shown.id in (facts.get("work"), PLACEHOLDER):
                self._words.pop(shown.id, None)
                self._words[shown.id] = tuple(str(facts.get(k) or "")
                                              for k in ("title", "artist", "date", "medium", "museum"))
                while len(self._words) > 4:
                    del self._words[next(iter(self._words))]
            words = self._words.get(shown.id, words)
        down = view is not None and (view.status.state is not SourceState.FRESH or bool(s and s.error))
        since = ""
        if down:
            stamp = view.status.last_ok or view.status.since
            since = self._when(stamp) if stamp else ""
        nxt = facts.get("next_at")
        next_at = self._when(nxt) if not down and isinstance(nxt, (int, float)) and nxt > t else ""
        return Model(note, picture, size, *words, self._when(t), next_at, down, since, self.alert)

    # ---- drawing
    def _frame(self, c: wx.C, x: float, y: float, w: float, h: float) -> None:
        f = FRAME
        c.rect(x - f - 6, y - f + 8, w + 2 * f + 12, h + 2 * f + 6, SHADOW, r=2)
        c.rect(x - f, y - f, w + 2 * f, h + 2 * f, GOLD)
        c.poly([(x - f, y - f), (x + w + f, y - f), (x + w, y), (x, y)], GOLD_HI)
        c.poly([(x - f, y + h + f), (x + w + f, y + h + f), (x + w, y + h), (x, y + h)], GOLD_LO)
        c.poly([(x + w + f, y - f), (x + w + f, y + h + f), (x + w, y + h), (x + w, y)], wx.mix(GOLD, GOLD_LO, 0.5))
        c.rect(x - f * .45, y - f * .45, w + f * .9, h + f * .9, None, outline=GOLD_LO, width=1.5)
        c.rect(x - 4, y - 4, w + 8, h + 8, LINER)

    def _state_words(self, c: wx.C, m: Model, x: float, y: float, anchor: str) -> float:
        """"all well" while nothing is open, else the pills of what is. Returns where they end (``anchor`` "r": begin)."""
        crit, warn, muted, unknown = m.alert
        if crit or warn or unknown:
            for level, n, word in (("unknown", unknown, "unknown"), ("warn", warn, "warning"),
                                   ("crit", crit, "critical")):
                if n:
                    w = P.badge(c, x, y - 7, level, f"{n} {word}", 16, anchor=anchor, bg=WALL)
                    x += -(w + 10) if anchor == "r" else w + 10
        elif not muted:
            if anchor == "r":
                x -= 26 + c.tw("all well", 22)
            P.sev_glyph(c, x + 9, y - 7, 18, "ok", bg=WALL)
            c.text(x + 26, y, "all well", 22, wx.GOOD)
        return x

    def _status(self, m: Model) -> tuple[str, str]:
        """``(line, mark)`` under the clock."""
        if m.down:
            return "not updated" + (f" since {m.since}" if m.since else ""), "unknown"
        return (f"next picture at {m.next_at}" if m.next_at else ""), ""

    def draw(self, c: wx.C, m: Model) -> None:
        c.rect(0, 0, wx.REF_W, wx.REF_H, WALL)
        line, mark = self._status(m)
        if m.note:
            bad = "cannot" in m.note or "not found" in m.note
            P.sev_glyph(c, 960, 440, 44, "unknown" if bad else "info", bg=WALL)
            c.text(960, 520, m.note, 32, wx.SOFT, anchor="ms")
            c.text(1888, 996, m.clock, 36, wx.LABEL, anchor="rs")
            self._state_words(c, m, 1888, 1030, "r")
        else:
            wide, x, y, w, h = place(*m.size, self.fit)
            self._frame(c, x, y, w, h)
            (self._below if wide else self._beside)(c, m, x, y, w, h, line, mark)
        P.footer(c, "Only works the museum marks public domain or CC0" if not m.note else "")

    def _below(self, c: wx.C, m: Model, x: float, y: float, w: float, h: float, line: str, mark: str) -> None:
        left, right = min(x - FRAME, 280), max(x + w + FRAME, 1640)
        c.text(right, 996, m.clock, 36, wx.LABEL, anchor="rs")
        width = 0.0
        if line:
            width = c.text(right, 1030, line, 22, wx.SOFT if mark else wx.DIM, anchor="rs") + 30
            if mark:
                P.sev_glyph(c, right - width + 10, 1022, 18, mark, bg=WALL)
                width += 26
        room = self._state_words(c, m, right - width, 1030, "r") - 30 - left
        beside_clock = right - left - c.tw(m.clock, 36) - 30
        c.text(left, 992, P.fit(c, m.title, 38, beside_clock, True), 38, wx.TXT, bold=True)
        about = "  ·  ".join(filter(None, (m.artist, m.date, m.medium, m.museum)))
        size = max(20.0, c.fit(about, 24, room))
        c.text(left, 1030, P.fit(c, about, size, room), size, wx.SOFT)

    def _beside(self, c: wx.C, m: Model, x: float, y: float, w: float, h: float, line: str, mark: str) -> None:
        lx, room = LABEL_X, 1888 - LABEL_X
        title = wrap(c, m.title, 64, room, 3)
        top = 440 - 38 * max(0, len(title) - 1)
        yy = top
        for row in title:
            c.text(lx, yy, row, 64, wx.TXT, bold=True)
            yy += 76
        yy -= 2
        for value, size, colour, step in ((m.artist, 40, wx.SOFT, 52), ("  ·  ".join(filter(None, (m.date, m.medium))),
                                                                       28, wx.LABEL, 50), (m.museum, 28, wx.LABEL, 0)):
            if value:
                c.text(lx, yy, P.fit(c, value, size, room), size, colour)
                yy += step or 0
        if title:
            c.rect(lx - 36, top - 60, 3, yy - top + 78, wx.TRACK)
        cw = c.text(lx, 1000, m.clock, 38, wx.LABEL)
        self._state_words(c, m, lx + cw + 28, 1000, "l")
        if line:
            tx = lx
            if mark:
                P.sev_glyph(c, lx + 9, 1025, 18, mark, bg=WALL)
                tx += 26
            c.text(tx, 1032, line, 22, wx.SOFT if mark else wx.DIM)

    # ---- the picture, at the display's own pixels
    def _draw_base(self, model: Any, bar: int) -> Image.Image:
        out = super()._draw_base(model, bar)
        w, h = self.size[0], max(16, self.size[1] - bar)
        s = min(w / wx.REF_W, h / wx.REF_H)
        pw, ph = max(1, round(wx.REF_W * s)), max(1, round(wx.REF_H * s))
        ox, oy = (w - pw) // 2, (h - ph) // 2
        # the wall reaches the edges of a screen of another shape
        for box in ((0, 0, ox, self.size[1]), (ox + pw, 0, self.size[0], self.size[1]),
                    (ox, 0, ox + pw, oy), (ox, oy + ph, ox + pw, self.size[1])):
            if box[2] > box[0] and box[3] > box[1]:
                out.paste(WALL, box)
        image = self._image
        if model.note or image is None or image.size != model.size:
            return out
        _wide, x, y, bw, bh = place(*model.size, self.fit)
        left, top = ox + round(x * s), oy + round(y * s)
        size = (max(1, round(bw * s)), max(1, round(bh * s)))
        key = (model.picture, id(image), size)
        if self._scaled is None or self._scaled[0] != key:
            self._scaled = (key, scaled(image, *size, "fill"))        # the place has the picture's own shape
            self.scalings += 1
        out.paste(self._scaled[1], (left, top))
        return out
