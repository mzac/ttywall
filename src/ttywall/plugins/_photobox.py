"""The photo boxes of ordinary pages, for any source that has photos (``Plugin.photos``, #905): ``<source>.photo``
(one photo) and ``<source>.strip`` (a few side by side). Pixel boxes on graphics displays; elsewhere one neutral line
(how many photos, never a name or a date).

Pictures come from the page's ``PhotoHub``: fetched only while a lit display shows the box, kept in memory only,
reduced once. A box has a slideshow of its own (the oldest photo of the box is replaced, one at a time), so it does
not disturb a photo page of the same source."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ttywall.core.photos import ORDERS
from ttywall.core.state import SourceState
from ttywall.plugins.base import SizeHints

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
MIN_DURATION, DEFAULT_DURATION, MAX_DURATION = 10, 30, 3600
MIN_COUNT, DEFAULT_COUNT, MAX_COUNT = 2, 3, 6
GAP = 10                            # between the photos of a strip, in pixels on a screen 1080 high

_SCHEMA = {
    "order": {"type": "string", "enum": list(ORDERS), "default": "shuffle", "title": "Order",
              "description": "As on the photo page"},
    "duration": {"type": "number", "minimum": MIN_DURATION, "maximum": MAX_DURATION, "default": DEFAULT_DURATION,
                 "title": "Seconds per photo", "description": "With several photos: seconds between changes"},
    "caption": {"type": "string", "enum": ["none", "date"], "default": "none", "title": "Caption",
                "description": "date: month and year each photo was taken"},
    "background": {"type": "string", "enum": ["blur", "black"], "default": "blur", "title": "Background",
                   "description": "Around a photo that is shown whole"},
}


def _month(taken: float, tz: str) -> str:
    if not taken:
        return ""
    try:
        d = datetime.fromtimestamp(taken, ZoneInfo(tz))
    except (KeyError, ValueError, OverflowError, OSError):
        return ""
    return f"{MONTHS[d.month - 1]} {d.year}"


class PhotoWidget:
    """``<source>.photo``: one photo in a box, filled when at most 18 % is cut away, else whole."""

    size_hints = SizeHints((24, 8), (60, 20))
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": _SCHEMA}

    def __init__(self, options: Any = None) -> None:
        self.o = dict(options or {})
        self.env: Any = None

    @property
    def count(self) -> int:
        return 1

    pixel_photos = True             # the server drops the picture when the screen goes off

    def bind(self, env: Any) -> None:
        self.env = env

    def _args(self, env: Any) -> tuple:
        order = self.o.get("order")
        try:
            duration = max(MIN_DURATION, min(MAX_DURATION, float(self.o.get("duration", DEFAULT_DURATION))))
        except (TypeError, ValueError):
            duration = float(DEFAULT_DURATION)
        return env.source, order if order in ORDERS else "shuffle", duration, 1.0, f"row{self.count}"

    # -- text (always works; never causes a fetch)
    def render(self, view: Any, canvas: Any, caps: Any) -> None:
        from ttywall.render.widgets import C_GREY

        env = self.env
        hub = getattr(env, "photos", None)
        state = hub.peek(*self._args(env)) if hub is not None else None
        if state is None or state.count is None:
            text = "[photos] waiting"
        elif not state.count:
            text = "[photos] none"
        else:
            text = f"[photos] {state.position} of {state.count}" if state.position else f"[photos] {state.count}"
        canvas.text_ellipsis(max(0, (canvas.w - len(text)) // 2), canvas.h // 2, text, canvas.w, C_GREY)

    # -- pixels
    def _stale(self, view: Any, tz: str) -> str:
        status = view.status
        since = status.last_ok or status.since
        if status.state is SourceState.FRESH or not since:
            return ""
        return f"not updated since {datetime.fromtimestamp(since, ZoneInfo(tz)):%H:%M}"

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        hub = getattr(env, "photos", None)
        if hub is None or self.o.get("pixels") in (False, "off"):
            return None
        state = hub.want(*self._args(env))
        frame = state.frame
        return ("photos", frame.seq if frame is not None else None, state.count == 0, state.error,
                self._stale(view, env.timezone), self.count, self.o.get("caption"), self.o.get("background"),
                env.bg, env.fg)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from PIL import Image, ImageDraw

        from ttywall.render.gfx.photos import _pill, compose, dither
        from ttywall.render.gfx.scene import font

        state = env.photos.drawn(*self._args(env))
        frame = state.frame
        size = max(11, min(w, h) // 18)
        if frame is None:
            out = Image.new("RGB", (w, h), env.bg)
            note = "No photos" if state.count == 0 else \
                "The photos cannot be shown" if state.error else "Waiting for photos"
            ImageDraw.Draw(out).text((w // 2, h // 2), note, font=font(size, True), fill=env.fg, anchor="mm")
            return out
        tiles = sorted(frame.tiles, key=lambda t: t.slot)
        shown = [(t.image, t.photo, t.new) for t in tiles] or [(frame.image, frame.photo, frame.new)]
        n = len(shown)
        gap = max(2, round(GAP * h / 1080)) if n > 1 else 0
        across = w >= h                                       # a tall box stacks them
        room = (w if across else h) - gap * (n - 1)
        out = Image.new("RGB", (w, h), env.bg)
        background = "black" if self.o.get("background") == "black" else "blur"
        for i, (img, photo, new) in enumerate(shown):
            a, b = round(i * room / n) + i * gap, round((i + 1) * room / n) + i * gap
            x, y, tw, th = (a, 0, b - a, h) if across else (0, a, w, b - a)
            tw, th = max(1, tw), max(1, th)
            rects: list = []
            tile = compose(img, tw, th, "auto", background, rects=rects)
            if env.fmt == "rgb565" and background == "blur" and rects != [(0, 0, tw, th)]:
                smooth = dither(tile)                         # the surround only, as on the photo page
                for rx, ry, rw, rh in rects:
                    smooth.paste(tile.crop((rx, ry, rx + rw, ry + rh)), (rx, ry))
                tile = smooth
            out.paste(tile, (x, y))
            small = max(10, min(tw, th) // 16)
            if new:
                _pill(out, "NEW", "tl", small, fill=(240, 170, 40), ink=(18, 10, 6), box=(x, y, tw, th))
            date = _month(photo.taken, env.timezone) if self.o.get("caption") == "date" else ""
            if date:
                _pill(out, date, "br", small, box=(x, y, tw, th))
        stale = self._stale(view, env.timezone)
        if stale:
            _pill(out, stale, "bl", max(10, size // 2), ink=(240, 170, 40))
        return out


class StripWidget(PhotoWidget):
    """``<source>.strip``: a few photos side by side (one above the other in a tall box)."""

    size_hints = SizeHints((48, 8), (120, 16))
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "count": {"type": "integer", "minimum": MIN_COUNT, "maximum": MAX_COUNT, "default": DEFAULT_COUNT,
                  "title": "Photos"}, **_SCHEMA}}

    @property
    def count(self) -> int:
        try:
            return max(MIN_COUNT, min(MAX_COUNT, int(self.o.get("count", DEFAULT_COUNT))))
        except (TypeError, ValueError):
            return DEFAULT_COUNT
