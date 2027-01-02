"""The picture of the ``due_dates.list`` box (#993): one line per date, the nearest first, with the state mark, the
name, the date and how far away it is. Values come from ``render/duemodel.py``. Pillow only, no I/O.

Amber and red, and the state marks, appear only on rows that have that level; a done row is dim."""
from __future__ import annotations

from PIL import Image

from ttywall.render import duemodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import wxcanvas as wx

ROW = 46            # pitch of a line
HEAD = 52           # the label and the counts


def _note(m: M.Model) -> str:
    if m.state:
        return f"old data: {m.state}"
    bad, soon = m.count("crit"), m.count("warn")
    parts = [f"{bad} red"] if bad else []
    parts += [f"{soon} amber"] if soon else []
    return " · ".join(parts) or "nothing near"


def _left(r: M.Row, narrow: bool) -> str:
    return "done" if r.done else (M.short_days if narrow else M.days_text)(r.days)


def _row(c: wx.C, y: float, w: float, r: M.Row, m: M.Model, cols: tuple[float, float], narrow: bool) -> None:
    """``cols``: the width of the days and of the date column (0: no dates)."""
    alarm = not r.done and r.level in ("warn", "crit")
    col = P.level_colour(r.level) if alarm else wx.DIM if r.done else wx.TXT
    cy = y + ROW / 2
    if alarm:
        c.rect(10, y + 3, w - 20, ROW - 6, wx.mix(col, wx.CARD, 0.88), r=8)
        P.sev_glyph(c, 36, cy, 24, r.level)
    else:
        c.circle(36, cy, 5, fill=wx.DIM if r.done else wx.LABEL)
    right = w - 22
    c.text(right, cy + 9, _left(r, narrow), 24, col, anchor="rs", bold=alarm)
    right -= cols[0] + 18
    if cols[1]:
        c.text(right, cy + 8, M.date_text(r.due, m.today), 20, wx.DIM if r.done else wx.LABEL, anchor="rs")
        right -= cols[1] + 18
    c.text(62, cy + 9, P.fit(c, r.name, 25, right - 62), 25, wx.DIM if r.done else wx.TXT)


def box_picture(m: M.Model, w: int, h: int) -> Image.Image:
    """The picture of a ``due_dates.list`` box of ``w`` x ``h`` pixels. A narrow box has no date column and short days
    ("2d late"); a box with few rows is drawn larger."""
    w, h = max(1, w), max(1, h)
    # wide enough for name and days at least, and for six lines; few rows are not blown up further than that
    scale = max(1e-3, min(w / 440, h / (HEAD + 12 + 6 * ROW)))
    c = P.canvas(w, h, scale)
    rw, rh = w / scale, h / scale
    if m.reason:
        c.rect(4, 4, rw - 8, rh - 8, wx.CARD, r=12, outline=wx.CARD_EDGE, width=1)
        c.text(rw / 2, rh / 2, P.fit(c, m.reason, 26, rw - 24), 26, wx.LABEL, anchor="mm")
        return c.done(w, h)
    level = P.worst([r.level for r in m.open])
    P.card(c, 4, 4, rw - 8, rh - 8, level=level, r=12)
    note = _note(m)
    noted = c.caps(rw - 20, 36, note, 15, wx.UNKNOWN if m.state else wx.LABEL, anchor="r", bold=False)
    title = m.title
    while len(title) > 1 and c.tw(title.upper(), 17, True) + 2.4 * len(title) > rw - noted - 56:
        title = title[:-2].rstrip() + "…"
    c.caps(22, 36, title, 17)
    fits = max(1, int((rh - HEAD - 10) // ROW))
    shown = m.rows if len(m.rows) <= fits else m.rows[:max(1, fits - 1)]
    narrow = rw < 760
    # as wide as what is shown needs: the rest is for the names
    cols = (max(c.tw(_left(r, narrow), 24, True) for r in shown),
            max(c.tw(M.date_text(r.due, m.today), 20) for r in shown) if rw >= 560 else 0)
    for i, r in enumerate(shown):
        _row(c, HEAD + i * ROW, rw, r, m, cols, narrow)
    if len(shown) < len(m.rows) and fits > len(shown):
        c.text(62, HEAD + len(shown) * ROW + 30, f"+{len(m.rows) - len(shown)} more", 20, wx.LABEL)
    return c.done(w, h)
