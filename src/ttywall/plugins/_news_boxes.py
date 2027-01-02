"""The boxes of the ``rss`` source (#903): ``headlines``, ``feature`` (also a pixel box) and ``ticker``."""

from __future__ import annotations

import textwrap
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, notice
from ttywall.render import newsmodel as M

_FEED = {"type": "string", "maxLength": 24, "title": "Feed", "description": "Only this feed (its short name)"}


def _seconds(default: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": 5, "maximum": 600, "default": default, "title": "Seconds per story"}


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False,
                                      "properties": {"feed": _FEED}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        self.feed = str(o.get("feed") or "").casefold()
        self.seconds = int(o.get("seconds") or 0)

    def news(self, view: SourceView) -> M.News | None:
        m = M.news(view)
        if m is None or not self.feed:
            return m
        return M.News(tuple(s for s in m.stories if s.feed.casefold() == self.feed),
                      tuple(f for f in m.feeds if f.name.casefold() == self.feed), m.state, m.read, m.tz,
                      m.hour_format)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = self.news(view)
        if m is None:
            notice(canvas, view, "waiting for data" if view.status.state.value == "fresh" else "no data")
            return
        if not m.stories:
            notice(canvas, view, "no feeds yet" if not m.feeds else
                   "no feed could be read" if not any(f.ok for f in m.feeds) else "no recent stories")
            return
        self.draw(m, view, canvas)

    def draw(self, m: M.News, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError


def _old(m: M.News) -> str:
    if m.state:
        return f"~ {m.state}: old headlines"
    failed = [f.name for f in m.feeds if not f.ok]
    return f"~ not read: {', '.join(failed)}" if failed else ""


class HeadlinesWidget(_Widget):
    """The newest stories: feed, age and title."""

    size_hints = SizeHints((40, 8), (90, 14), None, "both")

    def draw(self, m: M.News, view: SourceView, canvas: Canvas) -> None:
        w, h = canvas.w, canvas.h
        foot = _old(m)
        room = h - (1 if foot else 0)
        two = w < 70
        grey = bool(m.state)
        shown = m.stories[:max(1, room // (2 if two else 1))]
        name_w = min(16, max(len(s.feed) for s in shown))
        for i, s in enumerate(shown):
            colour = C_GREY if grey else M.console(s.colour)
            fg = C_GREY if grey else C_WHITE
            if two:
                y = i * 2
                canvas.text_ellipsis(0, y, s.title, w, fg, bold=True)
                name = s.feed[:max(1, w - 12)]
                if y + 1 < room:
                    canvas.text(0, y + 1, name, colour)
                    canvas.text_ellipsis(len(name), y + 1, f"  {M.ago(s.at, view.now)}", w - len(name), C_DIM)
            else:
                canvas.text_ellipsis(0, i, f"{M.age(s.at, view.now):>6}", 6, C_DIM)
                canvas.text_ellipsis(8, i, s.feed, name_w, colour, bold=True)
                canvas.text_ellipsis(10 + name_w, i, s.title, w - 10 - name_w, fg)
        if foot and h > 1:
            canvas.text_ellipsis(0, h - 1, foot, w, C_GREY)


def _lines(text: str, width: int, count: int) -> list[str]:
    if count <= 0 or width <= 0 or not text:
        return []
    return textwrap.wrap(text, width, max_lines=count, placeholder="…", break_long_words=True)


class FeatureWidget(_Widget):
    """One story large, another every few seconds. A pixel box on graphics displays."""

    size_hints = SizeHints((40, 8), (80, 16), None, "both")
    pixel_min = (40, 10)    # cells inside the border; smaller boxes keep the text
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "feed": _FEED, "seconds": _seconds(15),
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.seconds = self.seconds or 15
        px = (options or {}).get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false

    def draw(self, m: M.News, view: SourceView, canvas: Canvas) -> None:
        w, h = min(canvas.w, 100), canvas.h
        i = M.turn(len(m.stories), view.now, self.seconds)
        s = m.stories[i]
        grey = bool(m.state)
        name = s.feed[:max(1, w - 12)]
        canvas.text(0, 0, name, C_GREY if grey else M.console(s.colour), bold=True)
        canvas.text_ellipsis(len(name), 0, f"  {M.ago(s.at, view.now)}", canvas.w - len(name), C_DIM)
        foot = _old(m) or f"{i + 1}/{min(len(m.stories), M.ROTATE)}"
        y = 1
        for line in _lines(s.title, w, min(4, h - 2)):
            canvas.text_ellipsis(0, y, line, w, C_GREY if grey else C_WHITE, bold=True)
            y += 1
        y += 1
        for line in _lines(s.summary, w, h - 1 - y):
            canvas.text_ellipsis(0, y, line, w, C_GREY)
            y += 1
        canvas.text_ellipsis(0, h - 1, foot, canvas.w, C_DIM)

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        m = self.news(view)
        if m is None or not m.stories:
            return None
        return m.stories[M.turn(len(m.stories), now, self.seconds)], m.state, int(now // 60)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.news import box_picture

        m = self.news(view)
        return box_picture(m, M.turn(len(m.stories), now, self.seconds), int(now // 60) * 60, w, h)


class TickerWidget(_Widget):
    """One line: one headline at a time. It changes by headline and does not scroll."""

    size_hints = SizeHints((40, 1), (120, 1), (240, 3), "width")
    options_schema = {"type": "object", "additionalProperties": False,
                      "properties": {"feed": _FEED, "seconds": _seconds(10)}}

    def draw(self, m: M.News, view: SourceView, canvas: Canvas) -> None:
        s = m.stories[M.turn(len(m.stories), view.now, self.seconds or 10)]
        w = canvas.w
        grey = bool(m.state)
        name = s.feed[:max(1, w // 4)]
        canvas.text(0, 0, name, C_GREY if grey else M.console(s.colour), bold=True)
        tail = f"{m.state}, " if m.state else ""
        tail = f"  {tail}{M.age(s.at, view.now)}"
        x = len(name) + 2
        canvas.text_ellipsis(x, 0, s.title, w - x - len(tail), C_GREY if grey else C_WHITE)
        canvas.text_ellipsis(max(0, w - len(tail)), 0, tail, len(tail), C_DIM)
