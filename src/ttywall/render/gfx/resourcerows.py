"""Resource rows (#811, for #822, #823 and #794 too): a card per resource with its name, what is on now and a time
bar of the next hours, and the "now" line through all of them. Draws ``render/resourcemodel.Row`` values; Pillow only,
reference units."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ttywall.render import resourcemodel as R
from ttywall.render import roomsmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

NOW_FILL = (38, 104, 176)           # the event that is on (identity blue, not a state)
NOW_DONE = (27, 66, 112)            # its part that is over
NEXT_FILL = (28, 40, 60)
PAST_FILL = (22, 28, 38)
BAR_BG = (14, 18, 26)
HOUR_LINE = (24, 30, 41)
FREE = wx.HUMID
OUT_FILL = wx.mix(P.level_colour("warn"), wx.CARD, 0.65)     # out of order: amber, not the blue of a booking
NAME_X, NOW_X, BAR_X, BAR_END = 56, 396, 850, 1872
TOP, BOTTOM = 196, 1040


@dataclass(frozen=True)
class Axis:
    t0: float
    t1: float
    now: float

    def x(self, t: float) -> float:
        return BAR_X + (BAR_END - BAR_X) * (t - self.t0) / (self.t1 - self.t0)


def axis(now: float, tz: Any, hours: int = 7) -> Axis:
    """The full hour before ``now`` plus ``hours``: it slides on the hour, so the "now" line stays on the left."""
    d = datetime.fromtimestamp(now, tz)
    t0 = now - d.minute * 60 - d.second - d.microsecond / 1e6 - 3600
    return Axis(t0, t0 + hours * 3600, now)


def heights(n: int) -> tuple[int, int]:
    """(row height, gap) for ``n`` rows (at most 8)."""
    if n <= 6:
        return 130, 10
    return (112, 8) if n == 7 else (98, 8)


def hour_scale(c: wx.C, ax: Axis, tz: Any, hf: str) -> None:
    nx = ax.x(ax.now)
    t = ax.t0
    while t <= ax.t1 + 1:
        x = ax.x(t)
        d = datetime.fromtimestamp(t, tz)
        label = P.clock_label(d, hf, short=True)
        anchor = "ls" if t == ax.t0 else "rs" if t >= ax.t1 - 1 else "ms"
        half = c.tw(label, 22) / 2
        mid = x + (half if anchor == "ls" else -half if anchor == "rs" else 0)
        if abs(mid - nx) > half + 8:                # never struck through by the "now" line
            c.text(x, 182, label, 22, wx.LABEL, anchor=anchor)
        t += 3600


def now_line(c: wx.C, ax: Axis, bottom: float) -> None:
    x = ax.x(ax.now)
    c.line([(x, 150), (x, bottom + 6)], wx.BG, width=10, round_cap=False)
    c.line([(x, 150), (x, bottom + 6)], wx.TXT, width=4, round_cap=False)
    w = c.tw("NOW", 22, True) + 32
    c.rect(x - w / 2, 118, w, 38, wx.TXT, r=19)
    c.text(x, 137, "NOW", 22, P.INK, anchor="mm", bold=True)


def wrap(c: wx.C, s: str, size: float, room: float, lines: int = 2, bold: bool = False) -> list[str]:
    """Greedy word wrap; the last line gets an ellipsis when text is left over."""
    out, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and c.tw(t, size, bold) > room:
            out.append(cur)
            cur = word
        else:
            cur = t
    out.append(cur)
    if len(out) > lines:
        out = [*out[:lines - 1], " ".join(out[lines - 1:])]
    return [P.fit(c, line, size, room, bold) for line in out]


def row(c: wx.C, y: float, h: float, r: R.Row, board: M.Board, ax: Axis, hf: str) -> None:
    """One resource: card from ``y`` of height ``h``."""
    tz = M.zone(board.tz)
    old = bool(board.state or r.stale_since or r.state == R.UNKNOWN)
    small = h < 120
    P.card(c, 32, y, 1856, h, level="unknown" if old else "ok")
    mark = P.level_colour("warn") if r.state == R.OUT else wx.UNKNOWN if old else NOW_FILL if r.state == R.BUSY else P.CYAN if r.state == R.SOON else FREE
    c.rect(32, y + 14, 6, h - 28, mark, r=3)

    name_size = 32 if small else 38
    name = P.fit(c, r.name, name_size, NOW_X - NAME_X - 24, True)
    note = ""
    if r.state != R.UNKNOWN and r.stale_since is not None:
        note = f"read {_age(board.now - r.stale_since)} ago"
    elif old and board.age is not None and r.state != R.UNKNOWN:
        note = f"read {_age(board.age)} ago"
    ny = y + h / 2 + (-12 if note else 2)
    c.text(NAME_X, ny, name, name_size, wx.TXT, anchor="lm", bold=True)
    if note:
        P.sev_glyph(c, NAME_X + 10, ny + 40, 20, "unknown")
        c.text(NAME_X + 28, ny + 47, P.fit(c, note, 19, 300), 19, wx.LABEL)
    _now_column(c, y, h, r, board, hf, old)

    by, bh = y + (12 if small else 16), h - (24 if small else 32)
    c.rect(BAR_X, by, BAR_END - BAR_X, bh, BAR_BG, r=10)
    t = ax.t0 + 3600
    while t < ax.t1 - 1:
        c.line([(ax.x(t), by + 4), (ax.x(t), by + bh - 4)], HOUR_LINE, width=1.5, round_cap=False)
        t += 3600
    for s in r.slots:
        a, b = max(s.start, ax.t0), min(s.end, ax.t1)
        if b <= a:
            continue
        x0, w = ax.x(a) + 2, ax.x(b) - ax.x(a) - 4
        if w < 4:
            continue
        past, on = s.end <= ax.now, s.start <= ax.now < s.end
        fill = PAST_FILL if past else (OUT_FILL if s.out else NOW_FILL) if on else OUT_FILL if s.out else NEXT_FILL
        edge = None if on else wx.CARD_EDGE if past else wx.mix(P.CYAN, wx.CARD, 0.72)
        c.rect(x0, by, w, bh, fill, r=10, outline=edge, width=1.5)
        if on:                                      # its title is in the "on now" column; the bar says how long
            done = ax.x(ax.now) - x0
            if done > 12 and not s.out:
                c.rect(x0, by, min(done, w), bh, NOW_DONE, r=10)
            label = "all day" if s.detail == "all day" else f"until {M.until(s.end, board, hf)}"
            if x0 + w - ax.x(ax.now) > max(170, c.tw(label, 24) + 36):
                c.text(ax.x(ax.now) + 22, by + bh / 2, label, 24, wx.TXT, anchor="lm")
            continue
        if w < 110:
            continue
        head, body = (wx.DIM, wx.DIM) if past else (wx.LABEL, wx.SOFT)
        c.text(x0 + 14, by + (24 if small else 30), P.fit(c, M.clock(s.start, tz, hf), 20, w - 24, True), 20, head,
               bold=True)
        lines = 1 if small else 2
        for size in [24, 21, 19]:
            out = wrap(c, s.title, size, w - 26, lines)
            if not any(line.endswith("…") for line in out):
                break
        for k, line in enumerate(out):
            c.text(x0 + 14, by + (52 if small else 62) + k * (size + 4), line, size, body)


def _now_column(c: wx.C, y: float, h: float, r: R.Row, board: M.Board, hf: str, old: bool) -> None:
    room = BAR_X - NOW_X - 24
    small = h < 120
    if r.state == R.UNKNOWN:
        c.text(NOW_X, y + h * 0.5, "Not read", 30 if small else 36, wx.DIM, bold=True)
        c.text(NOW_X, y + h * 0.5 + (28 if small else 36), f"no data for this {board.noun}", 20 if small else 24, wx.DIM)
        return
    if r.state == R.OUT:
        size = 30 if small else 36
        P.sev_glyph(c, NOW_X + 15, y + h * 0.5 - size * 0.4, size * 0.85, "warn")
        c.text(NOW_X + 40, y + h * 0.5 + 1, "Out of order", size, P.level_colour("warn"), bold=True)
        parts = [r.note] if r.note else []
        if r.until is not None:
            parts.append(f"until {M.until(r.until, board, hf)}")
        if not parts and r.next:
            parts.append(f"next booking {M.when(r.next.start, board, hf)}")
        line = "  ·  ".join(parts)
        if line:
            c.text(NOW_X, y + h * 0.5 + (32 if small else 41), P.fit(c, line, 22 if small else 28, room),
                   22 if small else 28, wx.SOFT)
        return
    until = "" if r.until is None else f"until {M.until(r.until, board, hf)}"
    if r.now is None:
        word = board.free_text
        size = c.fit(word, 36 if small else 44, room, True)
        used = c.text(NOW_X, y + h * 0.5 + 1, P.fit(c, word, size, room, True), size, wx.LABEL if old else FREE,
                      bold=True)
        if r.state == R.SOON and r.next and not old:
            mins = max(1, int((r.next.start - board.now + 59) // 60))
            if used + 200 < room:
                P.badge(c, NOW_X + used + 18, y + h * 0.5 - size * 0.35, "info", f"in {mins} min", 16, solid=False)
        line = until or "for the rest of the day"
        if old:
            line = f"nothing known {until}".rstrip()
        c.text(NOW_X, y + h * 0.5 + (32 if small else 41), P.fit(c, line, 28 if not small else 22, room),
               22 if small else 28, wx.SOFT)
        return
    title = r.now.title
    tsize = 28 if small else 34
    under = until or "all day"
    if r.now.detail == "all day":
        under = "all day"
    elif r.now.detail:
        under = f"{under}  ·  {r.now.detail}"
    col = wx.SOFT if old else wx.TXT
    lines = wrap(c, title, tsize, room)
    if len(lines) == 1:
        c.text(NOW_X, y + h * 0.48, lines[0], tsize, col)
        c.text(NOW_X, y + h * 0.48 + (32 if small else 42), P.fit(c, under, 22 if small else 28, room),
               22 if small else 28, wx.SOFT)
        return
    tsize = 24 if small else 32
    for k, line in enumerate(wrap(c, title, tsize, room)):
        c.text(NOW_X, y + h * 0.36 + k * (tsize + 6), line, tsize, col)
    c.text(NOW_X, y + h - 12, P.fit(c, under, 20 if small else 24, room), 20 if small else 24, wx.SOFT)


def _age(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 90:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if h < 24 else f"{h // 24} days"
