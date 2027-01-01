"""board plugin: boards, a small local state operated from the keyboard, MQTT, the API and the Boards page (issue
#812, docs/plugins/board.md).

Nothing is fetched: the definitions are this source's ``boards`` option, the values live in the engine
(``ttywall.core.boards``, saved in the runtime state). It raises no problems.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

from ttywall.core import boards as B
from ttywall.core import scoreboard as S
from ttywall.plugin_api import Canvas, Column, Context, Plugin, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_GREY, C_WHITE
from ttywall.render.widgets import table


def _field_schema() -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False, "required": ["board", "id"],
        "properties": {
            "board": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,40}$", "title": "Board",
                      "description": "Id of the board the field belongs to"},
            "id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,40}$", "title": "Id",
                   "description": "Short name used in topics, commands and widget options"},
            "label": {"type": "string", "maxLength": 60, "title": "Label"},
            "type": {"enum": list(B.TYPES), "default": "number", "title": "Type"},
            "min": {"type": "number", "title": "Smallest", "description": "Number only"},
            "max": {"type": "number", "title": "Largest", "description": "Number only"},
            "step": {"type": "number", "default": 1, "title": "Step", "description": "Number only: what + and - add"},
            "max_length": {"type": "integer", "minimum": 1, "maximum": B.MAX_TEXT, "title": "Most characters",
                           "description": "Text only"},
            "choices": {"type": "string", "maxLength": 2000, "title": "Choices",
                        "description": "Choice only: separated by commas"},
            "columns": {"type": "string", "maxLength": 300, "title": "Columns",
                        "description": "List only: column names separated by commas (default: one column)"},
        },
    }


def _board_schema() -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False, "required": ["id"],
        "properties": {
            "id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,40}$", "title": "Id"},
            "label": {"type": "string", "maxLength": 60, "title": "Label"},
            "kind": {"type": "string", "maxLength": 30, "default": "generic", "title": "Kind",
                     "description": "scoreboard: a match with the fields of its sport; counter: order numbers and specials; "
                                    "generic otherwise"},
            "sport": {"enum": list(S.SPORTS), "default": "generic", "title": "Sport",
                      "description": "Scoreboard only: the preset"},
            "clock": {"enum": ["auto", "up", "down", "none"], "default": "auto", "title": "Clock",
                      "description": "Scoreboard only: which way it counts"},
            "period_minutes": {"type": "number", "minimum": 0.5, "maximum": 200, "title": "Minutes of a period"},
            "periods": {"type": "integer", "minimum": 1, "maximum": 20, "title": "Periods of a match"},
            "set_points": {"type": "integer", "minimum": 1, "maximum": 99, "title": "Points of a set"},
            "best_of": {"type": "integer", "minimum": 1, "maximum": 9, "title": "Best of (sets)"},
            "horn": {"type": "boolean", "default": False, "title": "Horn",
                     "description": "Ring the display bell when a period's time is up"},
            "ready_keep_minutes": {"type": "number", "minimum": 0, "maximum": 1440, "title": "Ready numbers leave after",
                                   "description": "Counter only: minutes; empty or 0: until collected"},
            "bell": {"type": "boolean", "default": False, "title": "Bell",
                     "description": "Counter only: ring the display bell when a number becomes ready"},
            "number_prefix": {"type": "string", "pattern": "^[A-Za-z]{0,2}$", "title": "Letter before a number",
                              "description": "Counter only: up to two letters, such as A for A47"},
        },
    }


# ---- widgets --------------------------------------------------------------------------------------------------

_BOARD_OPTION = {"type": "string", "title": "Board", "description": "Id of the board (default: the first one)"}


def board_of(view: SourceView, options: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The board a widget with ``options`` shows."""
    rows = view.facts.get("boards") or []
    want = str(options.get("board") or "")
    return next((r for r in rows if not want or r.get("id") == want), None)


def list_field(board: Mapping[str, Any], options: Mapping[str, Any]) -> Mapping[str, Any] | None:
    want = str(options.get("field") or "")
    return next((f for f in board.get("fields") or [] if f.get("type") == "list" and (not want or f.get("id") == want)),
                None)


def shown_fields(board: Mapping[str, Any], options: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    ids = [str(x) for x in options.get("fields") or []]
    fields = list(board.get("fields") or [])
    return [f for i in ids for f in fields if f.get("id") == i] if ids else fields


def value_text(f: Mapping[str, Any]) -> str:
    """A field's value on one line; ``-`` for one nobody has set."""
    v = f.get("value")
    if f.get("type") == "list":
        n = len(v or [])
        return f"{n} row{'s' if n != 1 else ''}" if n else "-"
    return "-" if v is None or v == "" else str(v)


class _Base:
    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.o = dict(options or {})


class FieldsWidget(_Base):
    """One row per field of a board: label and value. Options: ``board``, ``fields`` (ids, in that order)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "board": _BOARD_OPTION,
        "fields": {"type": "array", "items": {"type": "string"}, "title": "Fields",
                   "description": "Ids to show (default: all of them)"}}}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        board = board_of(view, self.o)
        fields = shown_fields(board, self.o) if board else []
        if not fields:
            canvas.text_ellipsis(0, 0, "no board" if board is None else "no fields", canvas.w, C_GREY)
            return
        wide = max(len(str(f.get("label", ""))) for f in fields)
        table(canvas, [Column("field", priority=5, max_width=max(8, min(wide, canvas.w // 2))),
                            Column("value", priority=9)],
                   [[str(f.get("label", "")), value_text(f)] for f in fields], header=False, fg=C_WHITE,
                   keys=[str(f.get("id")) for f in fields])


class ListWidget(_Base):
    """The rows of one list field. Options: ``board``, ``field`` (default: the first list)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "board": _BOARD_OPTION,
        "field": {"type": "string", "title": "List", "description": "Id of the list field (default: the first one)"}}}

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        board = board_of(view, self.o)
        f = list_field(board, self.o) if board else None
        if f is None:
            canvas.text_ellipsis(0, 0, "no board" if board is None else "no list", canvas.w, C_GREY)
            return
        rows = f.get("value") or []
        if not rows:
            canvas.text_ellipsis(0, 0, "empty", canvas.w, C_GREY)
            return
        columns = f.get("columns") or [f.get("label", "")]
        table(canvas, [Column(str(c), priority=9 if i == 0 else 5) for i, c in enumerate(columns)],
                   [list(r) for r in rows], header=len(columns) > 1, fg=C_WHITE,
                   keys=[str(i) for i in range(len(rows))])


from ttywall.plugins._counter_box import NumbersWidget, SpecialsWidget  # noqa: E402 (they use board_of)
from ttywall.plugins._scoreboard import LineWidget, ScoreWidget  # noqa: E402 (they use board_of)

FieldsWidget.size_hints = SizeHints((20, 3), (40, 8), None, "both")
ListWidget.size_hints = SizeHints((20, 4), (40, 12), None, "both")


# ---- the plugin ---------------------------------------------------------------------------------------------


def build_snapshot(source: str, eng: B.BoardEngine) -> Snapshot:
    rows = eng.rows(source)
    return Snapshot(items=(), facts={"boards": rows, "count": len(rows)})


class BoardPlugin(Plugin):
    api = 1
    name = "board"
    title = "Boards (scores, numbers, lists)"
    category = "time"
    summary = "Values somebody in the room sets: scores, numbers, short texts and lists."
    keywords = ("scoreboard", "counter", "list", "score", "order", "now serving", "specials")
    page_scenes = ("scoreboard", "counter")
    default_interval = 30.0
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "boards": {"type": "array", "maxItems": B.MAX_BOARDS, "items": _board_schema(), "title": "Boards",
                       "description": "The boards (the Boards page edits these and their fields)"},
            "fields": {"type": "array", "maxItems": B.MAX_BOARDS * B.MAX_FIELDS, "items": _field_schema(),
                       "title": "Fields", "description": "The fields of the boards, in the order they are shown"},
        },
    }
    widgets = {"fields": FieldsWidget, "list": ListWidget, "score": ScoreWidget, "line": LineWidget,
               "numbers": NumbersWidget,
               "specials": SpecialsWidget}

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        return B.check_options(options)

    async def run(self, ctx: Context) -> None:
        eng = B.engine()
        eng.configure(ctx.id, B.parse_defs(ctx.id, ctx.config))
        wake = asyncio.Event()
        eng.add_waker(wake.set)
        try:
            while True:
                eng.tick(ctx.id)
                wake.clear()
                ctx.publish(build_snapshot(ctx.id, eng))
                wait = max(1.0, ctx.interval / 2)
                if eng.running(ctx.id):  # a match clock: the text widgets show seconds
                    end = eng.next_end(ctx.id)
                    wait = 1.0 if end is None else min(1.0, end + 0.01)
                try:
                    await asyncio.wait_for(wake.wait(), wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        n = len(B.parse_defs(ctx.id, ctx.config))
        return f"{n} board{'s' if n != 1 else ''} defined"
