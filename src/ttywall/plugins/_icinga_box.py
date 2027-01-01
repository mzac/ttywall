"""The ``icinga.status`` widget (#832): the causes as text, and on graphics displays as a picture (the ``PixelBox``
half; ``render/gfx/icinga.py``). The values come from ``render/monitormodel.py``."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, notice
from ttywall.render import monitormodel as MM

_COLOUR = {"crit": C_RED, "warn": C_YELLOW, "unknown": C_GREY}
_WORD = {"crit": "CRIT", "warn": "WARN", "unknown": "UNKN"}


class StatusWidget:
    """What needs attention, folded into causes. Options: ``group_checks`` (hosts before the same check is one
    cause), ``agent_checks`` (services of one host with the same agent failure before they are one cause), ``hours``
    (6, 12 or 24 in the picture), ``pixels``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "group_checks": {"type": "integer", "minimum": 2, "maximum": 50, "default": 3,
                         "title": "Same check on this many hosts is one cause"},
        "agent_checks": {"type": "integer", "minimum": 2, "maximum": 50, "default": 3,
                         "title": "Unanswered checks of one host that make one cause"},
        "hours": {"enum": [6, 12, 24], "default": 12, "title": "Hours in the picture's chart"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}
    size_hints = SizeHints((40, 8), (80, 16), None, "both")
    pixel_min = (40, 10)

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.group_checks = int(o.get("group_checks", 3))
        self.agent_checks = int(o.get("agent_checks", 3))
        self.hours = int(o.get("hours", 12))
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def _read(self, view: Any, now: float, tz: str = "UTC") -> MM.Model:
        return MM.model(view, now, tz=tz, hours=self.hours, group_checks=self.group_checks,
                        agent_checks=self.agent_checks)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = self._read(view, view.now)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        w, h = canvas.w, canvas.h
        if w <= 0 or h <= 0:
            return
        if not m.total:
            canvas.text_ellipsis(0, 0, "All clear · nothing needs attention", w, C_GREEN, bold=True)
            if h > 1:
                canvas.text_ellipsis(0, 1, f"{MM.num(m.hosts_up)} hosts up · {MM.num(m.services[0])} services OK"
                                     + (f" · {m.n_handled} handled" if m.n_handled else ""), w, C_DIM)
            return
        head = f"{MM.plural(m.total, 'problem')} in {MM.plural(m.n_causes, 'cause')}"
        split = ", ".join(f"{MM.num(n)} {MM.LEVEL_WORD[k]}"
                          for k, n in (("crit", m.crit), ("warn", m.warn), ("unknown", m.unknown)) if n)
        canvas.text_ellipsis(0, 0, f"{head}  ({split})", w, _COLOUR[m.level], bold=True)
        room = h - 1 - (1 if m.n_handled else 0)
        shown = len(MM.row_plan(m.causes, room, 1, 1, 1, 0, m.more[0]))
        for y, c in enumerate(m.causes[:shown], 1):
            age = c.age
            canvas.text(0, y, _WORD[c.level], _COLOUR[c.level], bold=True)
            title = c.title + (f" ({c.n})" if c.n > 1 else "")
            end = max(0, w - len(age) - 1)
            canvas.text_ellipsis(5, y, title, max(0, end - 5), C_WHITE)
            x = 5 + len(title) + 2
            if end - x > 8:
                rest = f"{c.tag} · {c.detail}" if c.tag else c.detail
                canvas.text_ellipsis(x, y, rest, end - x, C_GREY)
            canvas.text(max(0, w - len(age)), y, age, C_WHITE if c.new else C_DIM, bold=c.new)
        more = MM.rest_line(m, shown)
        if more and 1 + shown < h:
            canvas.text_ellipsis(0, 1 + shown, more, w, C_DIM)
        if m.n_handled and h > 1:
            canvas.text_ellipsis(0, h - 1, f"{m.n_handled} handled (acknowledged or in a downtime)", w, C_DIM)

    # -- the picture
    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._read(view, now, env.timezone)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.icinga import box_picture

        return box_picture(self._model or self._read(view, now, env.timezone), w, h)
