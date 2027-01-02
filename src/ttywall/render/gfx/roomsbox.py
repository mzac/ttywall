"""The picture of the ``rooms.rooms`` box (#994): one line per room or instrument with its state mark, name, state,
until when and (in a wide box) what comes next, or
the note of a row out of order. Values come from ``render/roomsmodel.py``. Pillow only, no I/O."""
from __future__ import annotations

from PIL import Image

from ttywall.render import resourcemodel as R
from ttywall.render import roomsmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx
from ttywall.render.gfx.resourcerows import FREE, NOW_FILL

ROW = 46            # pitch of a line
HEAD = 52           # the label and the counts
WIDE = 900          # reference units from which "next" has its own column


def _words(board: M.Board, r: R.Row, hf: str) -> tuple[str, wx.RGB, str]:
    """(state, its colour, until when)."""
    until = "" if r.until is None else f"until {M.until(r.until, board, hf)}"
    old = bool(board.state or r.stale_since)
    if r.state == R.UNKNOWN:
        return "Not read", wx.DIM, ""
    if r.state == R.OUT:
        word, colour = "Out of order", P.level_colour("warn")
    elif r.state == R.BUSY:
        word, colour = "In use", wx.TXT
    elif r.state == R.SOON and r.next:
        word, colour = f"In {max(1, int((r.next.start - board.now + 59) // 60))} min", P.CYAN
    else:
        word, colour = board.free_text, FREE
    return word, wx.LABEL if old else colour, until


def _mark(c: wx.C, cy: float, r: R.Row, old: bool) -> None:
    """Free: a ring; in use: a disc; out of order: a triangle; unknown: a question mark. The shape tells them apart."""
    if r.state == R.OUT:
        P.sev_glyph(c, 36, cy, 24, "warn")
    elif r.state == R.UNKNOWN or old:
        P.sev_glyph(c, 36, cy, 22, "unknown")
    elif r.state == R.BUSY:
        c.circle(36, cy, 10, fill=NOW_FILL)
    else:
        c.circle(36, cy, 9, outline=P.CYAN if r.state == R.SOON else FREE, width=3)


def box_picture(board: M.Board, w: int, h: int, hf: str = "24h") -> Image.Image:
    """The picture of a ``rooms.rooms`` box of ``w`` x ``h`` pixels."""
    w, h = max(1, w), max(1, h)
    # wide enough for name, state and until at least, and for six lines; few rows are not blown up further than that
    scale = max(1e-3, min(w / 560, h / (HEAD + 12 + 6 * ROW)))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    P.card(c, 4, 4, rw - 8, rh - 8, level="unknown" if board.state else "ok", r=12)
    broken = sum(1 for r in board.rows if r.state == R.OUT)
    busy = sum(1 for r in board.rows if r.state == R.BUSY)
    note = f"old data: {board.state}" if board.state else \
        " · ".join([f"{busy} in use"] + ([f"{broken} out of order"] if broken else []))
    c.caps(rw - 20, 36, note, 15, wx.UNKNOWN if board.state else wx.LABEL, anchor="r", bold=False)
    c.caps(22, 36, board.heading, 17)
    fits = max(1, int((rh - HEAD - 10) // ROW))
    shown = board.rows if len(board.rows) <= fits else board.rows[:max(1, fits - 1)]
    words = [_words(board, r, hf) for r in shown]
    wide = rw >= WIDE
    # as wide as what is shown needs: the rest is for the names
    state_w = max(c.tw(word, 24, True) for word, _, _ in words)
    until_w = max(c.tw(until, 22) for _, _, until in words)
    next_w = (rw - 84 - state_w - until_w) * 0.5 if wide else 0
    for i, (r, (word, colour, until)) in enumerate(zip(shown, words)):
        y = HEAD + i * ROW + ROW / 2 + 9
        old = bool(board.state or r.stale_since)
        _mark(c, y - 9, r, old)
        right = rw - 22
        if wide:
            text, shade = f"{M.when(r.next.start, board, hf)}  {r.next.title}" if r.next else "", wx.LABEL
            if r.state == R.OUT and r.note:     # why it is out of order matters more than the next booking
                text, shade = r.note, wx.SOFT
            if text:
                c.text(right - next_w, y - 1, P.fit(c, text, 20, next_w), 20, shade)
            right -= next_w + 18
        c.text(right, y - 1, until, 22, wx.SOFT, anchor="rs")
        right -= until_w + (18 if until_w else 0)
        c.text(right - state_w, y, word, 24, colour, bold=True)
        c.text(62, y, P.fit(c, r.name, 25, right - state_w - 80), 25, wx.SOFT if old else wx.TXT)
    if len(shown) < len(board.rows):
        c.text(62, HEAD + len(shown) * ROW + 30, f"+{len(board.rows) - len(shown)} more", 20, wx.LABEL)
    return c.done(w, h)
