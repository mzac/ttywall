"""The core ``note`` widget (issue #131): static text in a box (an on-call number, a Wi-Fi name, instructions).

Options (``OPTIONS_SCHEMA``, checked like every widget option): ``text`` (required, several lines, at most
``MAX_TEXT`` characters), ``align`` (``left`` | ``center`` | ``right``), ``valign`` (``top`` | ``middle`` |
``bottom``), ``colour`` (a colour role: ``white``, ``grey``, ``dim``, ``green``, ``amber``, ``red``, ``cyan``,
``blue``), ``bold`` and ``big``. ``big`` draws a short text made only of digits (``0-9 : . - `` and spaces, e.g. a
phone number) in the big digits of ``render/bignum.py``, as large as fits; any other text is drawn as normal text.
Long lines are wrapped at word boundaries; what does not fit is cut with an ellipsis. The text is sanitised before it
reaches the grid. The widget reads no source: it is static.
"""

from __future__ import annotations

import textwrap
from typing import Any, Mapping

from ttywall.render import widgets as W
from ttywall.render.bignum import big_number, big_size, fit_best
from ttywall.render.cells import Canvas, sanitize

MAX_TEXT = 2000
COLOURS: dict[str, int] = {
    "white": W.C_WHITE, "grey": W.C_GREY, "dim": W.C_DIM, "green": W.C_GREEN, "amber": W.C_AMBER, "red": W.C_RED,
    "cyan": W.C_CYAN, "blue": W.C_LIGHTBLUE,
}
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string", "maxLength": MAX_TEXT},
        "align": {"enum": ["left", "center", "right"]},
        "valign": {"enum": ["top", "middle", "bottom"]},
        "colour": {"enum": list(COLOURS)},
        "bold": {"type": "boolean"},
        "big": {"type": "boolean"},
    },
    "required": ["text"],
}
_BIG_CHARS = set("0123456789:.- ")


def _lines(text: str, width: int) -> list[str]:
    out: list[str] = []
    for para in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        para = sanitize(para).rstrip()
        if not para:
            out.append("")
            continue
        body = para.lstrip()
        # Keep a leading indent, but at most half the width: textwrap never ends when the indent fills the line.
        indent = " " * min(len(para) - len(body), width // 2)
        out.extend(indent + ln for ln in textwrap.wrap(body, max(1, width - len(indent)), break_long_words=True,
                                                         break_on_hyphens=False) or [""])
    return out


def _x(align: str, w: int, n: int) -> int:
    return max(0, (w - n) // 2) if align == "center" else max(0, w - n) if align == "right" else 0


def draw_note(canvas: Canvas, options: Mapping[str, Any]) -> None:
    """Draw the note into ``canvas`` (the inside of its box)."""
    w, h = canvas.w, canvas.h
    if w <= 0 or h <= 0:
        return
    text = options.get("text")
    if not isinstance(text, str) or not text.strip():
        canvas.text_ellipsis(0, 0, "note: set text", w, W.C_AMBER)
        return
    fg = COLOURS.get(str(options.get("colour") or "white"), W.C_WHITE)
    align, valign = str(options.get("align") or "left"), str(options.get("valign") or "top")
    bold = bool(options.get("bold"))
    one = " ".join(text.split())
    if options.get("big") and h >= 3 and one and set(one) <= _BIG_CHARS and one.strip(" "):
        k, st = fit_best(one, w, h, canvas.glyphs)
        if k:
            bw, bh = big_size(one, canvas.glyphs, k, st)
            y = max(0, (h - bh) // 2) if valign == "middle" else max(0, h - bh) if valign == "bottom" else 0
            big_number(canvas, _x(align, w, bw), y, one, fg, k, style=st)
            return
    lines = _lines(text, w)
    if len(lines) > h:
        lines = lines[:h]
        lines[-1] = (lines[-1][: max(0, w - 1)] + canvas.glyphs.ellipsis) if lines[-1] else canvas.glyphs.ellipsis
    y0 = max(0, (h - len(lines)) // 2) if valign == "middle" else max(0, h - len(lines)) if valign == "bottom" else 0
    for j, ln in enumerate(lines):
        if ln:
            canvas.text_ellipsis(_x(align, w, len(ln)), y0 + j, ln, w, fg, bold=bold)
