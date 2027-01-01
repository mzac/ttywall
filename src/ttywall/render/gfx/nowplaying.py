"""The Now playing page (#824, scene ``nowplaying``): the title as large as it fits, the artist and album under it, a
progress bar, the next songs and the earlier ones at the right and the last hour as one block per song. Type only: no
cover art, no lyrics. The values come from ``render/nowplayingmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Hashable

from ttywall.render import nowplayingmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.transitmodel import zone

PINK, BLUE, SAND = (244, 143, 177), (110, 150, 255), (214, 200, 160)
# who is who, never how it is: no amber and no red
HUES = (wx.PRESS, wx.HUMID, wx.COLD, PINK, SAND, BLUE)
X0, WIDE = 124, 1150                     # the song
RX, RW = 1392, 496                       # up next and earlier
SX, SW, SY, SH = 72, 1816, 926, 62       # the last hour
BEFORE, AFTER = 3600, 720


def colours(names: list[str]) -> dict[str, tuple[int, int, int]]:
    """A colour for each artist: the hash of the name, or the next one no other name of the picture has."""
    out: dict[str, tuple[int, int, int]] = {}
    for name in names:
        if name in out:
            continue
        k = hashlib.sha256(name.encode("utf-8", "replace")).digest()[0] % len(HUES)
        used = set(out.values())
        if len(used) < len(HUES):
            while HUES[k] in used:
                k = (k + 1) % len(HUES)
        out[name] = HUES[k]
    return out


def shrink(c: wx.C, s: str, size: float, room: float, bold: bool = False, least: float = 0.8) -> tuple[str, float]:
    """``s`` smaller (to ``least`` of the size) before it is cut."""
    size = max(size * least, c.fit(s, size, room * 0.97, bold))     # a hair of room: widths do not scale exactly
    return P.fit(c, s, size, room, bold), size


def title_lines(c: wx.C, title: str, width: float = WIDE, top: int = 150, low: int = 84) -> tuple[int, list[str]]:
    """The title on one or two lines, as large as fits: ``(size, lines)``. Smaller first, cut only at ``low``."""
    words = title.split()
    options = [[title]] + [[" ".join(words[:i]), " ".join(words[i:])] for i in range(len(words) - 1, 0, -1)]
    best: tuple[int, list[str]] | None = None
    for lines in options:
        size = top
        while size > low and max(c.tw(t, size, True) for t in lines) > width:
            size -= 2
        if max(c.tw(t, size, True) for t in lines) > width:
            continue
        if len(lines) == 1 and size >= 120:
            return size, lines
        if best is None or size > best[0]:
            best = size, lines
    if best is not None:
        return best
    first, rest = "", list(words)                 # too long for two lines: as many words as fit, the rest cut
    while rest and c.tw(f"{first} {rest[0]}".strip(), low, True) <= width:
        first = f"{first} {rest.pop(0)}".strip()
    if not first:                                 # one word wider than a line: break inside it
        first = title
        while first and c.tw(first, low, True) > width:
            first = first[:-1]
        rest = [title[len(first):]]
    return low, [first, P.fit(c, " ".join(rest).strip(), low, width, True)]


class NowPlayingScene(P.PartsScene):
    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "inherit", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Now playing"
        self.tz_name = str(tz)
        self.tz = zone(str(tz))
        self.hour_format = "12h" if hour_format == "12h" else "24h"

    def _clock(self, t: float) -> str:
        return M.clock(t, self.tz_name, self.hour_format)

    def model(self, view: Any, t: float) -> Hashable:
        m = M.model(view)
        elapsed = m.elapsed(t) if m.on else None
        return m, None if elapsed is None else int(elapsed), int(t // 60), int(t // 10)

    def parts(self, model: Any) -> list:
        m, elapsed, minute, tick = model
        now = tick * 10.0
        names = [m.artist] if m.on else []
        names += [s.artist for s in reversed(m.spans) if not s.paused]
        names += [q.artist for q in m.queue] + [h.artist for h in m.history[:3]]
        hues = colours(names)
        song = (m.reason, m.state, m.title, m.artist, m.album, m.year, m.idle_text, hues.get(m.artist))
        side = (m.reason, m.mode, m.queue if m.on else (), m.history[:3], tuple(sorted(hues.items())))
        strip = (m.reason, m.on, m.spans, m.queue, tick, m.started, m.duration, tuple(sorted(hues.items())))
        return [
            ("head", (0, 0, 1920, 116), (m.reason, m.state, m.player, minute), lambda c: self._head(c, m, minute * 60.0)),
            ("song", (32, 116, 1336, 560), song, lambda c: self._song(c, m, hues)),
            ("progress", (32, 680, 1336, 180), (m.on, m.state, elapsed, m.duration, m.started, hues.get(m.artist)),
             lambda c: self._progress(c, m, elapsed, hues)),
            ("side", (1376, 116, 532, 744), side, lambda c: self._side(c, m, hues)),
            ("strip", (32, 872, 1888, 168), strip, lambda c: self._strip(c, m, hues, now)),
            ("foot", (0, 1048, 1920, 32), m.mode, lambda c: self._foot(c, m)),
        ]

    # ---- parts
    def _head(self, c: wx.C, m: M.Model, now: float) -> None:
        """The slim header of the approved mockup: no strip, the picture is the page."""
        when = datetime.fromtimestamp(now, self.tz)
        right = c.clock_block(P.clock_label(when, self.hour_format), f"{when:%A}", f"{when.day} {when:%B %Y}",
                              56, 32, 56) - 24
        title = P.fit(c, self.title, 40, 700, True)
        c.text(32, 54, title, 40, wx.TXT, bold=True)
        x = 32 + c.tw(title, 40, True) + 20
        live = not m.reason
        colour = wx.LIVE if live and m.state == "playing" else wx.LABEL
        c.circle(x + 7, 40, 7, fill=colour)
        if not live:
            c.circle(x + 7, 40, 3.5, fill=wx.BG)
        wl = c.caps(x + 22, 47, m.word if live else "Stale", 16, colour)
        if m.player:
            at = x + 22 + wl + 18
            c.text(at, 48, P.fit(c, f"player {m.player}", 18, right - at), 18, wx.LABEL)

    def _foot(self, c: wx.C, m: M.Model) -> None:
        who = "Home Assistant's media player" if m.mode == "homeassistant" else "MPD"
        P.footer(c, f"From the answers of {who}  ·  read only, nothing is controlled  ·  no cover art, no lyrics")

    def _song(self, c: wx.C, m: M.Model, hues: dict) -> None:
        if m.reason:
            P.sev_glyph(c, X0 + 30, 348, 60, "unknown", wx.BG)
            c.text(X0 + 84, 362, P.fit(c, m.reason.capitalize(), 44, WIDE - 90, True), 44, wx.TXT, bold=True)
            c.text(X0 + 84, 410, "What is playing is not known.", 26, wx.LABEL)
            return
        if not m.on:
            size, lines = title_lines(c, m.idle_text, top=96, low=56)
            for i, text in enumerate(lines):
                c.text(X0, 360 + i * size * 1.15, text, size, wx.SOFT, bold=True)
            return
        acc = hues[m.artist]
        size, lines = title_lines(c, m.title)
        lh = size * 1.12
        y = 250 + (0 if len(lines) == 2 else lh * 0.5)
        top = y - size * 0.80
        ink = wx.TXT if m.state == "playing" else wx.SOFT
        for text in lines:
            c.text(X0 - size * 0.04, y, text, size, ink, bold=True)
            y += lh
        y += 2
        if m.artist:                              # a radio stream often has none
            artist, fs = shrink(c, m.artist, 72, WIDE, least=0.6)
            c.text(X0, y, artist, fs, acc)
            y += 70
        else:
            y -= 20
        album = "  ·  ".join(x for x in (m.album, m.year) if x)
        if album:
            text, fs = shrink(c, album, 36, WIDE)
            c.text(X0, y, text, fs, wx.LABEL)
        c.rect(72, top, 12, y + 6 - top, acc, r=6)

    def _progress(self, c: wx.C, m: M.Model, elapsed: int | None, hues: dict) -> None:
        if not m.on or elapsed is None:
            return
        acc = hues[m.artist] if m.state == "playing" else wx.LABEL
        by = 716
        if m.duration is None:                    # a stream: no end, no bar
            c.text(X0, by + 76, M.mmss(elapsed), 48, wx.TXT)
            return
        c.rect(X0, by, WIDE, 16, wx.TRACK, r=8)
        pw = WIDE * min(1.0, elapsed / m.duration)
        if pw >= 2:
            c.rect(X0, by, pw, 16, acc, r=8)
        c.circle(X0 + pw, by + 8, 15, fill=wx.TXT)
        c.text(X0, by + 76, M.mmss(elapsed), 48, wx.TXT)
        c.text(X0 + WIDE, by + 76, M.mmss(m.duration), 48, wx.LABEL, anchor="rs")
        if m.state == "paused":
            word = "paused"
        else:
            word = "" if m.started is None else f"ends {self._clock(m.started + m.duration)}"
        c.text(X0 + WIDE / 2, by + 72, word, 26, wx.DIM, anchor="ms")

    def _side(self, c: wx.C, m: M.Model, hues: dict) -> None:
        y = 150
        if not m.reason:
            c.caps(RX, y, "Up next", 17)
            queue = m.queue[:3] if m.on else ()
            if not queue:
                c.text(RX, y + 48, m.no_queue, 26, wx.SOFT)
            cy = y + 26
            for q in queue:
                P.card(c, RX, cy, RW, 108)
                c.rect(RX, cy + 18, 6, 72, hues.get(q.artist, wx.LABEL), r=3)
                length = "" if q.length is None else M.mmss(q.length)
                room = RW - 26 - 22 - (c.tw(length, 26) + 16 if length else 0)
                text, fs = shrink(c, q.title, 34, room, True)
                c.text(RX + 26, cy + 50, text, fs, wx.TXT, bold=True)
                text, fs = shrink(c, q.artist, 25, RW - 48)
                c.text(RX + 26, cy + 86, text, fs, wx.SOFT)
                c.text(RX + RW - 22, cy + 50, length, 26, wx.LABEL, anchor="rs")
                cy += 122
        y = 590
        c.caps(RX, y, "Earlier", 17)
        if m.reason and m.seen:
            c.caps(RX + RW, y, f"as of {self._clock(m.seen)}", 13, wx.DIM, anchor="r", bold=False)
        if not m.history:
            c.text(RX, y + 48, "Nothing before this yet", 26, wx.SOFT)
        yy = y + 50
        col = 118 if self.hour_format == "12h" else 84
        for h in m.history[:3]:
            c.text(RX, yy, self._clock(h.at), 24, wx.LABEL)
            text, fs = shrink(c, h.title, 27, RW - col)
            c.text(RX + col, yy, text, fs, wx.SOFT)
            text, fs = shrink(c, h.artist, 21, RW - col)
            c.text(RX + col, yy + 30, text, fs, wx.DIM)
            yy += 74

    def _strip(self, c: wx.C, m: M.Model, hues: dict, now: float) -> None:
        if m.reason:
            now = m.seen
        if not now:
            return
        t0, t1 = now - BEFORE, now + AFTER

        def x(t: float) -> float:
            return SX + (t - t0) / (t1 - t0) * SW

        c.caps(SX, 896, "The last hour", 17)
        c.caps(SX + SW, 896, "one block per song  ·  colour = artist", 13, wx.DIM, anchor="r", bold=False)
        c.rect(SX, SY, SW, SH, wx.mix(wx.BG, wx.CARD, 0.5), r=10)

        def block(a: float, b: float, col: tuple, outline: bool = False, dim: bool = True) -> None:
            a, b = max(a, t0), min(b, t1)
            if b - a < 20:
                return
            xa, xb = x(a) + 2, x(b) - 2
            if outline:
                c.rect(xa, SY + 6, xb - xa, SH - 12, None, r=6, outline=wx.mix(col, wx.BG, 0.45), width=2)
            else:
                c.rect(xa, SY + 6, xb - xa, SH - 12, wx.mix(col, wx.BG, 0.45) if dim else col, r=6)

        last = len(m.spans) - 1
        for i, s in enumerate(m.spans):
            end = s.b if s.b is not None else now
            if s.paused:
                if x(min(end, t1)) - x(max(s.a, t0)) > 80:
                    c.text((x(max(s.a, t0)) + x(min(end, t1))) / 2, SY + SH / 2 + 7, "paused", 18, wx.DIM, anchor="ms")
                continue
            block(s.a, end, hues.get(s.artist, wx.LABEL), dim=not (m.on and i == last and s.b is None))
        if m.on and m.state == "playing" and m.started is not None and m.duration:
            acc = hues.get(m.artist, wx.LABEL)
            end = m.started + m.duration
            if end > now:
                block(now, end, wx.mix(acc, wx.BG, 0.5))
            t = max(end, now)
            for q in m.queue:
                if q.length is None:
                    break
                block(t, t + q.length, hues.get(q.artist, wx.LABEL), outline=True)
                t += q.length
        tick = int(t0 // 900 + 1) * 900
        while tick < t1:
            if abs(tick - now) > 240:
                c.rect(x(tick) - 1, SY + SH + 4, 2, 8, wx.DIM)
                c.text(x(tick), SY + SH + 38, self._clock(tick), 22, wx.LABEL, anchor="ms")
            tick += 900
        c.rect(x(now) - 1.5, SY - 8, 3, SH + 16, wx.TXT if not m.reason else wx.DIM)
        c.text(x(now), SY + SH + 38, "now" if not m.reason else self._clock(now), 22, wx.TXT, anchor="ms", bold=True)
