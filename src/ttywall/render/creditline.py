"""The credit of a box's sources on the box (#805, docs/INTERFACES.md 30.1): a required credit the widget did not
print itself goes on the bottom line of the box when the whole of it fits, and is always in the details view."""
from __future__ import annotations

from typing import Iterable

from ttywall.core.credit import Credit, credit_of
from ttywall.core.state import Store
from ttywall.render import widgets as W
from ttywall.render.cells import BoxMark, Canvas

SEP = " · "


def credits_of(store: Store, sources: Iterable[str]) -> tuple[Credit, ...]:
    """The distinct credits of ``sources``, in their order."""
    known = store.source_ids()
    found = (credit_of(store.view(s).facts) for s in sources if s in known)
    return tuple(dict.fromkeys(c for c in found if c is not None))


def _printed(canvas: Canvas, mark: BoxMark, text: str) -> bool:
    """The widget shows the credit's words itself."""
    x, rows = mark.ix, range(mark.iy, min(mark.iy + mark.ih, canvas.grid.rows))
    return any(text in canvas.grid.row_text(y)[x:x + mark.iw] for y in rows)


def draw_credit(canvas: Canvas, mark: BoxMark, bordered: bool) -> bool:
    """Print the required credits of ``mark.credits`` on the last line of the box ``canvas``: on the bottom border,
    or, without a border, on the last row when that is empty. Never cut: what does not fit whole stays in the details
    view (without its licence first, when only the credit itself fits). True when something was printed."""
    wanted = [c for c in mark.credits if c.required and not _printed(canvas, mark, c.text)]
    if not wanted or canvas.h < (2 if bordered else 1):
        return False
    y = canvas.h - 1
    if bordered:
        room = canvas.w - 6      # two border cells and a space on each side
    else:
        room = canvas.w
        if any(canvas.get(i, y)[0] != ord(" ") for i in range(canvas.w)):
            return False
    text = ""
    for c in wanted:
        for part in (c.line, c.text):
            joined = f"{text}{SEP}{part}" if text else part
            if len(joined) <= room:
                text = joined
                break
    if not text:
        return False
    if bordered:
        _ch, fg, bg, attrs = canvas.get(canvas.w - 3, y)
        canvas.text(canvas.w - len(text) - 4, y, f" {text} ", fg, bg, bool(attrs & 1))
    else:
        canvas.text(canvas.w - len(text), y, text, W.C_DIM)
    return True
