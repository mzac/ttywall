"""The text widgets of a board of kind scoreboard (#813): ``score`` (names and the score in block digits, period and
clock, from 40x8) and ``line`` (one line for a status row)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import scoreboard as S
from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREEN, C_GREY, C_WHITE, draw_big, notice
from ttywall.render import scoreboardmodel as M
from ttywall.render.bignum import big_size, fit_best

TEXT_COLOURS = {"teal": 6, "violet": 13, "blue": 12, "sky": 14, "white": 15}

_BOARD = {"type": "string", "title": "Board", "description": "Id of the scoreboard (default: the first one)"}


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False,
                                      "properties": {"board": _BOARD}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.board = str((options or {}).get("board") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        row = M.board_row(view.facts, self.board)
        if row is None:
            notice(canvas, view, "no scoreboard")
            return
        self.draw(M.match_of(row, view.now), canvas)

    def draw(self, m: M.Match, canvas: Canvas) -> None:
        raise NotImplementedError


def _centre(canvas: Canvas, x: int, y: int, w: int, text: str, fg: int, bold: bool = False) -> None:
    canvas.text_ellipsis(x + max(0, (w - len(text)) // 2), y, text, min(w, len(text)), fg, bold=bold)


def _name(name: str, width: int) -> str:
    """The name, cut after a whole word when it does not fit."""
    if len(name) <= width:
        return name
    cut = name[:width + 1].rsplit(" ", 1)[0].rstrip()
    return cut if 0 < len(cut) <= width else name[:max(0, width - 1)] + "~"


class ScoreWidget(_Widget):
    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def draw(self, m: M.Match, canvas: Canvas) -> None:
        w, h = canvas.w, canvas.h
        half = (w - 3) // 2
        digits_h = max(1, h - 3)
        texts = [str(m.home.score), str(m.away.score)]
        # one size for both scores: the one the longer of them takes
        scale, style = fit_best(max(texts, key=len), half, digits_h, canvas.glyphs)
        for x, side, text in ((0, m.home, texts[0]), (w - half, m.away, texts[1])):
            fg = TEXT_COLOURS.get(side.colour, C_WHITE)
            name = _name(side.name, half - (2 if side.serving else 0))
            _centre(canvas, x, 0, half, ("* " if side.serving else "") + name, fg, True)
            if scale:
                bw, bh = big_size(text, canvas.glyphs, scale, style)
                draw_big(canvas, x + max(0, (half - bw) // 2), 1 + max(0, (digits_h - bh) // 2), text, C_WHITE, bw, bh,
                         scale)
            else:
                _centre(canvas, x, 1, half, text, C_WHITE, True)
        if m.clock is not None:
            word = S.status_word(m.rules, {}, m.clock)
            line = f"{m.period_word} {m.period}   {m.clock.text}  {word}"
            fg = C_GREEN if m.clock.state == "running" else C_WHITE
        else:
            line, fg = f"{m.period_word} {m.period}", C_WHITE
            if m.winner:
                line = f"match won by {m.home.name if m.winner == 'home' else m.away.name}"
        if h >= 3:
            _centre(canvas, 0, h - 2, w, line[:w], fg, True)
        extra = []
        if m.rules.sets:
            extra.append(f"{m.period_word.lower()}s {m.home.sets} : {m.away.sets}")
        if m.rules.fouls:
            extra.append(f"fouls {m.home.fouls}-{m.away.fouls}")
        if m.rules.timeouts:
            extra.append(f"timeouts left {M.timeouts_left(m, m.home)}-{M.timeouts_left(m, m.away)}")
        if not m.rules.sets and len(m.results) > 1:
            extra.append("  ".join(f"{S.period_short(m.rules, n)} {a}:{b}" for n, a, b, _c in m.results))
        if h >= 4:
            while len(extra) > 1 and len("   ".join(extra)) > w:      # whole entries only
                extra.pop()
            _centre(canvas, 0, h - 1, w, "   ".join(extra)[:w], C_GREY)


class LineWidget(_Widget):
    size_hints = SizeHints((40, 3), (80, 3), None, "width")

    def draw(self, m: M.Match, canvas: Canvas) -> None:
        canvas.text_ellipsis(0, 0, M.line_text(m), canvas.w, C_CYAN if m.on else C_DIM if m.winner else C_WHITE,
                             bold=m.on)
