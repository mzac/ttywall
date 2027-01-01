"""The core ``machines`` box (#823): one row per machine with its state in words, from any source. Two columns when the
box is wide. Options: ``rows`` (``core/makerspaceopts.py``) and ``time_format``."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import makerspaceopts as O
from ttywall.core.state import Store
from ttywall.render import machinesmodel as M
from ttywall.render.cells import Canvas

OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {"rows": O.ROWS_SCHEMA, "time_format": {"enum": ["24h", "12h"]}},
}
_COLOURS = {M.FREE: 2, M.BUSY: 6, M.OUT: 3, M.UNKNOWN: 7}
C_WHITE, C_GREY = 15, 7


def draw_machines(canvas: Canvas, store: Store, options: Mapping[str, Any], now: float) -> None:
    try:
        rows = O.rows(options.get("rows"))
    except ValueError as e:
        canvas.text_ellipsis(0, 0, str(e), canvas.w, C_GREY)
        return
    if not rows:
        canvas.text_ellipsis(0, 0, "no machines in this box", canvas.w, C_GREY)
        return
    machines = M.evaluate(rows, lambda s: store.view(s) if s in store.source_ids() else None, now,
                          str(options.get("time_format") or "24h"))
    head = 1 if canvas.h > 2 else 0
    if head:
        canvas.text_ellipsis(0, 0, M.summary(machines), canvas.w, C_GREY)
    height = max(1, canvas.h - head)
    cols = 2 if canvas.w >= 70 and len(machines) > height else 1
    cw = (canvas.w - (cols - 1) * 2) // cols
    room = height * cols
    shown = machines if len(machines) <= room else machines[:room - 1]
    wn = max(8, min(max(len(m.name) for m in shown), cw - 14))
    for i, m in enumerate(shown):
        x, y = (i // height) * (cw + 2), head + i % height
        canvas.text_ellipsis(x, y, m.name, wn, C_WHITE, bold=True)
        word = M.WORDS[m.state]
        canvas.text_ellipsis(x + wn + 1, y, word, cw - wn - 1, _COLOURS[m.state], bold=m.state != M.FREE)
        left = cw - wn - len(word) - 3
        if m.note and left > 3:
            canvas.text_ellipsis(x + wn + len(word) + 3, y, m.note, left, C_GREY)
    if len(shown) < len(machines):
        i = len(shown)
        canvas.text_ellipsis((i // height) * (cw + 2), head + i % height, f"+{len(machines) - i} more", cw, C_GREY)
