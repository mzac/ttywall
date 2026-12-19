"""The core ``template`` widget (issue #200): text with ``{{ expression }}`` placeholders filled from the facts and
items of the sources (language: ``core/template.py``).

Options (``OPTIONS_SCHEMA``, checked like every widget option): ``text`` (required, several lines, at most
``MAX_TEXT`` characters), ``align`` (``left`` | ``center`` | ``right``), ``valign`` (``top`` | ``middle`` |
``bottom``), ``colour`` (a colour role, as the ``note`` widget), ``bold``. A missing value shows as ``--`` (amber), a
mistake in a placeholder as ``[error: ...]`` (red) in its place, a value of a stale or failed source dim. Long lines
wrap at word boundaries; what does not fit is cut with an ellipsis. All text is sanitised before it reaches the grid.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import template as T
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize
from ttywall.render.notewidget import COLOURS

MAX_TEXT = 2000
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string", "maxLength": MAX_TEXT},
        "align": {"enum": ["left", "center", "right"]},
        "valign": {"enum": ["top", "middle", "bottom"]},
        "colour": {"enum": list(COLOURS)},
        "bold": {"type": "boolean"},
    },
    "required": ["text"],
}

Cell = tuple[str, "str | None", bool]  # character, colour name, bold


def _lines(segs: list[T.Seg], width: int) -> list[list[Cell]]:
    """Cut the pieces into lines of at most ``width`` cells: at newlines, then greedily at spaces."""
    rows: list[list[Cell]] = [[]]
    for s in segs:
        for ch_i, part in enumerate(s.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            if ch_i:
                rows.append([])
            rows[-1].extend((c, s.colour, s.bold) for c in sanitize(part))
    out: list[list[Cell]] = []
    for row in rows:
        while len(row) > width:
            cut = next((i for i in range(width, 0, -1) if row[i][0] == " "), 0)
            if cut <= 0:
                cut = width
            head, row = row[:cut], row[cut:]
            while row and row[0][0] == " ":
                row = row[1:]
            out.append(_rstrip(head))
        out.append(_rstrip(row))
    return out


def _rstrip(row: list[Cell]) -> list[Cell]:
    while row and row[-1][0] == " ":
        row = row[:-1]
    return row


def draw_template(canvas: Canvas, store: Any, options: Mapping[str, Any], now: float) -> None:
    """Draw the filled template into ``canvas`` (the inside of its box)."""
    w, h = canvas.w, canvas.h
    if w <= 0 or h <= 0:
        return
    text = options.get("text")
    if not isinstance(text, str) or not text.strip():
        canvas.text_ellipsis(0, 0, "template: set text", w, W.C_AMBER)
        return
    base = COLOURS.get(str(options.get("colour") or "white"), W.C_WHITE)
    bold_all = bool(options.get("bold"))
    align, valign = str(options.get("align") or "left"), str(options.get("valign") or "top")
    lines = _lines(T.render(text, store, now).segs, w)
    if len(lines) > h:
        lines = lines[:h]
        last = lines[-1][: max(0, w - 1)]
        lines[-1] = last + [(canvas.glyphs.ellipsis, None, False)]
    y0 = max(0, (h - len(lines)) // 2) if valign == "middle" else max(0, h - len(lines)) if valign == "bottom" else 0
    for j, row in enumerate(lines):
        x0 = max(0, (w - len(row)) // 2) if align == "center" else max(0, w - len(row)) if align == "right" else 0
        for i, (ch, colour, bold) in enumerate(row):
            if ch != " ":
                canvas.text_ellipsis(x0 + i, y0 + j, ch, 1, COLOURS[colour] if colour else base, bold=bold or bold_all)
