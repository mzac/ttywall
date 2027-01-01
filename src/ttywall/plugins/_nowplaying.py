"""The history of the ``nowplaying`` source (memory only) and its text widgets ``now``, ``queue`` and ``history``
(#824). The widgets read the same model as the full-screen page (``render/nowplayingmodel.py``)."""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, SizeHints, SourceView, TermProfile
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREEN, C_GREY, C_WHITE, C_YELLOW, draw_table, notice
from ttywall.render import nowplayingmodel as M

HOUR = 3600.0
MAX_PLAYS, MAX_SPANS = 40, 120


class History:
    """What has been played since ttywall began to look. Kept in memory only: MPD has no history command."""

    def __init__(self) -> None:
        self.plays: list[dict[str, Any]] = []     # oldest first: {title, artist, at}
        self.spans: list[dict[str, Any]] = []     # {a, b (None: running), artist, title, paused}
        self.current = False                      # the last play is on the player now (playing or paused)
        self.seen: float | None = None
        self._elapsed = 0.0

    def _close(self, t: float) -> None:
        if self.spans and self.spans[-1]["b"] is None:
            s = self.spans[-1]
            s["b"] = max(s["a"], t)

    def _open(self, a: float, title: str, artist: str, paused: bool = False) -> None:
        self.spans.append({"a": a, "b": None, "artist": artist, "title": title, "paused": paused})

    def update(self, now: float, state: str, title: str = "", artist: str = "", elapsed: float | None = None,
               length: float | None = None, max_gap: float = 60.0) -> None:
        lost = self.seen is not None and now - self.seen > max_gap      # the player was not read for a while
        if lost:
            self._close(self.seen)
        last = self.plays[-1] if self.current and self.plays else None
        same = last is not None and (last["title"], last["artist"]) == (title, artist)
        running = self.spans[-1] if self.spans and self.spans[-1]["b"] is None else None
        if state == "playing" and title:
            again = (same and length and elapsed is not None and elapsed < 10
                     and self._elapsed + (now - (self.seen or now)) > length - 20 and self._elapsed > elapsed + 10)
            if not same or again:
                self._close(now - min(elapsed or 0.0, max(0.0, now - (self.seen or 0.0))))
                # not before the end of the last one: the elapsed time of a radio stream runs on over its titles
                end = max((s["b"] for s in self.spans if s["b"] is not None), default=None)
                at = now - (elapsed or 0.0)
                at = at if end is None else min(now, max(end, at))
                a = round(max(at, now - HOUR))
                self.plays.append({"title": title, "artist": artist, "at": round(at)})
                self._open(a, title, artist)
            elif running is None or running["paused"]:
                self._close(now)
                self._open(round(now), title, artist)
            self.current = True
        elif state == "paused" and title:
            if not same:
                self._close(now)
                self.current = False
            elif running is not None and not running["paused"]:
                self._close(now)
                self._open(round(now), "", "", paused=True)
        else:
            self._close(now)
            self.current = False
        self.seen, self._elapsed = now, elapsed or 0.0
        del self.plays[:-MAX_PLAYS]
        self.spans = [s for s in self.spans if s["b"] is None or s["b"] > now - HOUR][-MAX_SPANS:]

    def earlier(self, keep: int) -> list[dict[str, Any]]:
        """The songs before the one on the player, newest first."""
        past = self.plays[:-1] if self.current else self.plays
        return [dict(p) for p in reversed(past)][:max(0, keep)]


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (80, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass


def _head(canvas: Canvas, view: SourceView, m: M.Model, title: str) -> None:
    if m.reason:
        canvas.text_ellipsis(0, 0, f"{title}  ({m.reason})", canvas.w, C_YELLOW, bold=True)
    else:
        canvas.text_ellipsis(0, 0, title, canvas.w, C_WHITE, bold=True)


class NowWidget(_Widget):
    """The song on the player: title, artist, album and a progress bar."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        _head(canvas, view, m, m.word)
        if not m.on:
            canvas.text_ellipsis(0, 2, m.idle_text, canvas.w, C_GREY)
            return
        gap = 1 if canvas.h >= 12 else 0
        y = 1 + gap
        canvas.text_ellipsis(0, y, m.title, canvas.w, C_WHITE if m.state == "playing" else C_GREY, bold=True)
        canvas.text_ellipsis(0, y + 1, m.artist, canvas.w, C_CYAN)
        album = "  ·  ".join(x for x in (m.album, m.year) if x)
        canvas.text_ellipsis(0, y + 2, album, canvas.w, C_GREY)
        y += 3 + gap
        elapsed = m.elapsed(view.now)
        if elapsed is None or y >= canvas.h:
            return
        left, right = M.mmss(elapsed), "" if m.duration is None else M.mmss(m.duration)
        if m.duration is None:
            canvas.text_ellipsis(0, y, left, canvas.w, C_WHITE)
            return
        width = max(0, canvas.w - len(left) - len(right) - 2)
        full = round(width * elapsed / m.duration)
        shades = canvas.glyphs.shades
        canvas.text(0, y, left, C_WHITE)
        canvas.text(len(left) + 1, y, shades[-1] * full + shades[1] * (width - full),
                    C_GREEN if m.state == "playing" else C_DIM)
        canvas.text(canvas.w - len(right), y, right, C_GREY)


class QueueWidget(_Widget):
    """The next titles of the queue (MPD)."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view)
        if m.reason:
            notice(canvas, view, m.reason)
            return
        _head(canvas, view, m, "Up next")
        if not m.queue:
            canvas.text_ellipsis(0, 1, m.no_queue, canvas.w, C_GREY)
            return
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1),
                   [Column("TITLE", 12, 9), Column("ARTIST", 10, 6), Column("LENGTH", 6, 3, "r")],
                   [[t.title, t.artist, "" if t.length is None else M.mmss(t.length)] for t in m.queue])


class HistoryWidget(_Widget):
    """The last titles with the time they began."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        m = M.model(view)
        if not m.history:
            notice(canvas, view, m.reason or "nothing played before this yet")
            return
        _head(canvas, view, m, "Earlier")
        draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1),
                   [Column("TIME", 5, 8), Column("TITLE", 12, 9), Column("ARTIST", 10, 6)],
                   [[M.clock(t.at, view.tz, "24h"), t.title, t.artist] for t in m.history])
