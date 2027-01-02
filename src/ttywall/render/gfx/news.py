"""The news page (#903, design "front page"): ``graphics: {scene: news, source}``. One story large with its summary and
a bar that counts down to the next one, seven more beside it, and a lane per feed with a mark for each story of the last
12 hours. With the keyboard a story can be opened: title, summary and a QR code of its link. ``box_picture`` is the
``rss.feature`` box. Drawn from ``render/newsmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Any, Hashable
from zoneinfo import ZoneInfo

from PIL import Image

from ttywall.render import newsmodel as M
from ttywall.render import qrencode as Q
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

NEXT = 7
PAPER: tuple[int, int, int] = (234, 237, 243)       # behind the QR code: the kit's text colour
NOTE = "Headlines, short summaries and links from the feeds you chose"


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ValueError, KeyError, OSError):
        return ZoneInfo("UTC")


def wrap(c: wx.C, text: str, size: float, room: float, lines: int, bold: bool = False) -> tuple[list[str], bool]:
    """``text`` in at most ``lines`` lines ``room`` wide; True when something was left out (the last line ends in …).
    A word wider than a line (or a script without spaces) is broken."""
    words: list[str] = []
    for word in text.split():
        while c.tw(word, size, bold) > room and len(word) > 1:
            n = len(word) - 1
            while n > 1 and c.tw(word[:n], size, bold) > room:
                n -= 1
            words.append(word[:n])
            word = word[n:]
        words.append(word)
    out: list[str] = []
    cur = ""
    for word in words:
        t = f"{cur} {word}".strip()
        if not cur or c.tw(t, size, bold) <= room:
            cur = t
        else:
            out.append(cur)
            cur = word
    if cur:
        out.append(cur)
    if len(out) <= lines:
        return out, False
    out = out[:max(1, lines)]
    last = out[-1]
    while last and c.tw(last + " …", size, bold) > room:
        space = last.rfind(" ")
        last = last[:space if space > len(last) // 2 else -1]       # whole words, unless one fills the line
    out[-1] = last.rstrip(" ,;:.-") + " …"
    return out, True


def headline(c: wx.C, text: str, room: float, sizes: list[float], lines: int) -> tuple[list[str], float]:
    """The largest of ``sizes`` at which ``text`` fits in three lines, else ``lines`` lines; at the smallest size it is
    cut with an ellipsis."""
    for size in sizes:
        out, cut = wrap(c, text, size, room, lines, True)
        if not cut and (len(out) <= 3 or size != sizes[0]):
            return out, size
    return out, size


def tag(c: wx.C, x: float, y: float, colour: str, name: str, note: str, size: float) -> None:
    col = M.colour_of(colour)
    c.rect(x, y - size * .82, size * .82, size * .82, col, r=4)
    w = c.text(x + size * 1.25, y, name, size, wx.mix(col, wx.TXT, .25), bold=True)
    c.text(x + size * 1.25 + w + 16, y, note, size, wx.LABEL)


def lead(c: wx.C, s: M.Story, x: float, y: float, w: float, h: float, now: float) -> None:
    """The lead story in its card; the bottom 40 units stay free for the bar."""
    P.card(c, x, y, w, h)
    c.rect(x, y, 12, h, M.colour_of(s.colour), r=6)
    left, room = x + 48, w - 100
    tag(c, left, y + 66, s.colour, s.feed, M.ago(s.at, now), 28)
    end = y + h - 49
    if s.summary:
        lines, size = headline(c, s.title, room, [80, 70, 62], 4)
        base = y + 160
    else:
        lines, size = headline(c, s.title, room, [92, 80, 68], 4)
        base = y + 110 + max(size, (end - y - 110 - len(lines) * size * 1.18) / 2)
    for line in lines:
        c.text(left - 2, base, line, size, wx.TXT, bold=True)
        base += size * 1.175
    if s.summary:
        base += 2
        fit = min(4, int((end - base) // 46) + 1)
        if fit > 0:
            for line in wrap(c, s.summary, 32, room - 10, fit)[0]:
                c.text(left, base, line, 32, wx.SOFT)
                base += 46


def lanes(c: wx.C, x: float, y: float, w: float, h: float, m: M.News, now: float, hf: str, tz: ZoneInfo) -> None:
    P.card(c, x, y, w, h, "The last 12 hours", "one mark per story")
    left, right = x + 230, x + w - 120
    for k in range(0, 13, 3):
        gx = right - (right - left) * k / 12
        c.line([(gx, y + 50), (gx, y + h - 36)], wx.GRID, 1.5)
        word = "now" if k == 0 else P.clock_label(datetime.fromtimestamp(now - k * 3600, tz), hf)
        c.text(gx, y + h - 12, word, 16, wx.TXT if k == 0 else wx.LABEL, anchor="ms", bold=k == 0)
    n = len(m.feeds)
    if not n:
        c.text(x + w / 2, y + h / 2 + 16, "No feeds", 26, wx.SOFT, anchor="ms")
        return
    step = (h - 88) / max(5, n)
    size, mark = (19, 22) if n <= 5 else (15, min(16, step - 4))
    top = y + 62 + (max(5, n) - n) * step / 2
    for i, f in enumerate(m.feeds):
        yy = top + step * i + step * .3
        c.text(x + 22, yy + size * .32, P.fit(c, f.name, size, 196), size, wx.SOFT if f.ok else wx.LABEL)
        c.line([(left, yy), (right, yy)], wx.GRID, 1.5)
        count = 0
        for at in f.marks:
            if now - M.WINDOW <= at:
                count += 1
                mx = right - (right - left) * max(0.0, now - at) / M.WINDOW
                c.rect(mx - 5, yy - mark / 2, 10, mark, M.colour_of(f.colour), r=4)
        word = str(count) if f.ok else "not read"
        c.text(x + w - 24, yy + size * .32, word, size if f.ok else 15, wx.TXT if f.ok else wx.UNKNOWN, anchor="rs")


def upcoming(c: wx.C, x: float, y: float, w: float, h: float, stories: tuple[M.Story, ...], now: float) -> None:
    P.card(c, x, y, w, h, "Next")
    top = y + 72
    if not stories:
        c.text(x + 22, top + 20, "No other stories", 26, wx.LABEL)
    for s in stories[:NEXT]:
        c.rect(x + 22, top - 16, 6, 92, M.colour_of(s.colour), r=3)
        lines = wrap(c, s.title, 28, w - 70, 2, True)[0]
        for i, line in enumerate(lines):
            c.text(x + 46, top + 8 + i * 34, line, 28, wx.TXT, bold=True)
        c.text(x + 46, top + 6 + len(lines) * 34, f"{s.feed}  ·  {M.ago(s.at, now)}", 20, wx.LABEL)
        top += 122


@lru_cache(maxsize=16)
def qr_modules(link: str) -> tuple[tuple[bool, ...], ...] | None:
    try:
        return Q.encode(link, "M").modules if link else None
    except Q.QrError:
        return None


def opened(c: wx.C, s: M.Story, index: int, total: int, now: float, when: str) -> None:
    x, y, w, h = 32, 124, 1856, 916
    P.card(c, x, y, w, h)
    c.rect(x, y, 12, h, M.colour_of(s.colour), r=6)
    tag(c, 90, 204, s.colour, s.feed, f"{M.ago(s.at, now)}  ·  {when}", 30)
    lines, size = headline(c, s.title, 1700, [92, 76, 62], 3)
    base = 320
    for line in lines:
        c.text(88, base, line, size, wx.TXT, bold=True)
        base += size * 1.2
    top = base - size * 1.2 + size * .25 + 40
    modules = qr_modules(s.link)
    text_w = 1130 if modules else 1700
    sy = max(base + 14, top + 20)
    for line in wrap(c, s.summary or "The feed gives no summary for this story.", 38, text_w,
                     max(1, min(6, int((940 - sy) // 56) + 1)))[0]:
        c.text(90, sy, line, 38, wx.SOFT if s.summary else wx.LABEL)
        sy += 56
    if modules:
        n = len(modules)
        cell = max(3, min(10, int((970 - max(top, 520)) // (n + 8))))       # a quiet zone of four modules
        side = cell * (n + 8)
        qx, qy = 1564 - side / 2, 962 - side
        c.rect(qx, qy, side, side, PAPER, r=12)
        for j, row in enumerate(modules):
            i = 0
            while i < n:                    # runs of dark modules, so that no seams show between them
                if not row[i]:
                    i += 1
                    continue
                k = i
                while k < n and row[k]:
                    k += 1
                c.rect(qx + (i + 4) * cell, qy + (j + 4) * cell, (k - i) * cell, cell, wx.BG)
                i = k
        c.text(1564, 1004, "Read it on your phone", 24, wx.LABEL, anchor="ms")
    c.text(90, 1000, f"Story {index + 1} of {total}", 24, wx.LABEL)


class NewsScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "", hour_format: str = "24h",
                 turn: int = 20, server_tz: str = "UTC", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "News"
        self.tz, self.server_tz = str(tz), str(server_tz)
        self.hour_format, self.turn = hour_format, max(5, int(turn))
        self._picked: tuple[str | None, bool] = (None, False)

    def set_view(self, key: str | None, opened_: bool = False) -> None:
        """The story the keyboard picked (None: the lead changes by itself) and whether it is open."""
        if (key, bool(opened_)) != self._picked:
            self._picked, self._model_key = (key, bool(opened_)), None

    def model(self, view: Any, t: float) -> Hashable:
        minute = int(t // 60) * 60
        m = M.news(view)
        if m is None:
            missing = "source not found" if view is None else "waiting for data"
            if view is not None and view.status.state.value != "stale":
                missing = M.STATES.get(view.status.state.value, "not a news source")
            return missing, None, -1, False, None, minute
        key, is_open = self._picked
        i = M.index_of(m, key)
        if i is not None:
            return "", m, i, is_open, None, minute
        step = None
        i = M.turn(len(m.stories), t, self.turn)
        if min(len(m.stories), M.ROTATE) > 1:
            step = int(t % self.turn)
        return "", m, i, False, step, minute

    # ---- parts
    def _clock(self, m: M.News | None, minute: int) -> tuple[ZoneInfo, str, str, str]:
        tz = _zone(self.tz or (m.tz if m else "") or self.server_tz)
        now = datetime.fromtimestamp(minute, tz)
        return tz, P.clock_label(now, self.hour_format), f"{now:%A}", f"{now.day} {now:%B %Y}"

    def _header(self, c: wx.C, missing: str, m: M.News | None, minute: int) -> None:
        _, clock, weekday, date = self._clock(m, minute)
        if m is None:
            P.header(c, self.title, clock, weekday, date, live=False, live_word=missing,
                     alarms=[("unknown", missing)], quiet="", strip_mono=False)
            return
        info = [f"{len(m.feeds)} {'feed' if len(m.feeds) == 1 else 'feeds'}"]
        if m.read is not None and m.feeds:
            info.append(f"read {M.ago(m.read, minute + 59)}")
        failed = sum(1 for f in m.feeds if not f.ok)
        alarms = [("unknown", m.state)] if m.state else \
            [("unknown", f"{failed} {'feed' if failed == 1 else 'feeds'} not read")] if failed else []
        count, newest = M.window(m, minute)
        if not m.feeds:
            strip = "Add a feed to this source to see its headlines"
        else:
            strip = f"{count} {'story' if count == 1 else 'stories'} in the last 12 hours"
            if newest is not None:
                strip += f"  ·  newest {M.ago(newest, minute)}"
            if m.state:
                strip = f"Old headlines ({m.state})  ·  {strip}"
        P.header(c, self.title, clock, weekday, date, live=not m.state, live_word=m.state.capitalize(),
                 info="  ·  ".join(info), strip=strip, alarms=alarms, quiet="", strip_mono=False)

    def parts(self, model: Any) -> list:
        missing, m, i, is_open, step, minute = model
        head = (missing, minute, self.hour_format) if m is None else \
            (m.feeds, m.state, m.read, m.tz, minute, self.hour_format)
        out = [("head", (0, 0, 1920, 120), head, lambda c: self._header(c, missing, m, minute))]
        if m is None or not m.stories:
            text = missing.capitalize() if m is None else "No feeds yet" if not m.feeds else \
                "No feed could be read" if not any(f.ok for f in m.feeds) else "No recent stories"
            level = "unknown" if m is None or m.state or (m.feeds and not any(f.ok for f in m.feeds)) else "info"

            def empty(c: wx.C) -> None:
                P.card(c, 32, 124, 1856, 916, "News", level="unknown" if level == "unknown" else "ok")
                P.sev_glyph(c, 960, 520, 60, level)
                c.text(960, 620, text, 40, wx.TXT, anchor="ms", bold=True)

            out.append(("empty", (0, 120, 1920, 924), (text, level), empty))
            out.append(self._foot(NOTE))
            return out
        s, total = m.stories[i], len(m.stories)
        tz = self._clock(m, minute)[0]
        if is_open:
            when = P.clock_label(datetime.fromtimestamp(s.at, tz), self.hour_format)
            out.append(("open", (0, 120, 1920, 924), (s, i, total, minute, when),
                        lambda c: opened(c, s, i, total, minute, when)))
            out.append(self._foot("Up and Down: other stories  ·  Esc: back"))
            return out
        following = tuple(m.stories[(i + k) % total] for k in range(1, min(NEXT + 1, total)))
        out.append(("lead", (0, 120, 1170, 662), (s, minute), lambda c: lead(c, s, 32, 124, 1130, 650, minute)))
        if step is not None:
            def bar(c: wx.C) -> None:
                c.rect(72, 736, 1060, 22, wx.CARD)
                c.rect(80, 744, 1034, 5, wx.TRACK, r=2)
                c.rect(80, 744, 1034 * (step + 1) / self.turn, 5, M.colour_of(s.colour), r=2)

            out.append(("bar", (72, 736, 1060, 22), (step, s.colour, self.turn), bar))
        out.append(("next", (1170, 120, 750, 924), (following, minute),
                    lambda c: upcoming(c, 1178, 124, 710, 916, following, minute)))
        out.append(("lanes", (0, 782, 1170, 262), (m.feeds, minute, self.hour_format, str(tz)),
                    lambda c: lanes(c, 32, 790, 1130, 250, m, minute, self.hour_format, tz)))
        changes = step is not None
        out.append(self._foot(f"{NOTE}  ·  the lead changes every {self.turn} s" if changes else NOTE))
        return out

    def _foot(self, text: str) -> tuple:
        credit = self._credit
        return "foot", (0, 1044, 1920, 36), (text, credit), lambda c: P.footer(c, text)


def box_picture(m: M.News, i: int, now: float, w: int, h: int) -> Image.Image:
    """The ``rss.feature`` box as ``w`` x ``h`` pixels: designed at 960 x 540 and scaled; a low box drops the
    summary."""
    s = m.stories[i]
    scale = max(0.05, min(w / 960, h / 540))
    uw, uh = w / scale, h / scale
    c = wx.C(scale=scale, size=(uw, uh), bg=wx.CARD)
    c.rect(0, 0, 10, uh, M.colour_of(s.colour))
    left, room = 40, uw - 70
    note = f"{m.state}, {M.ago(s.at, now)}" if m.state else M.ago(s.at, now)
    tag(c, left, 58, s.colour, s.feed, note, 30)
    size = 60
    lines, cut = wrap(c, s.title, size, room, max(1, min(3, int((uh - 90) // 72))), True)
    if cut:
        size = 48
        lines = wrap(c, s.title, size, room, max(1, min(4, int((uh - 90) // 58))), True)[0]
    base = 90 + size
    for line in lines:
        c.text(left, base, line, size, wx.TXT if not m.state else wx.SOFT, bold=True)
        base += size * 1.18
    fit = int((uh - 20 - base) // 42)
    if s.summary and fit > 0:
        for line in wrap(c, s.summary, 30, room, min(5, fit))[0]:
            c.text(left, base + 4, line, 30, wx.SOFT)
            base += 42
    return c.done(w, h).convert("RGB")
