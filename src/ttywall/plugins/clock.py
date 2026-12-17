"""clock plugin: time and date facts in a configured timezone, plus a widget."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ttywall.plugin_api import (Canvas, Context, Plugin, Snapshot, SourceView, TermProfile, big_number, big_size,
                                fit_scale)
from ttywall.plugin_api import SizeHints

C_WHITE = 15
C_GREY = 7


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown timezone {name!r}") from None


def clock_facts(now: float, tz: str = "UTC") -> dict[str, Any]:
    dt = datetime.fromtimestamp(now, _zone(tz))
    return {
        "epoch": int(now),
        "time": dt.strftime("%H:%M:%S"),
        "time_hm": dt.strftime("%H:%M"),
        "date": dt.strftime("%Y-%m-%d"),
        "weekday": dt.strftime("%A"),
        "tz": tz,
        "tz_abbr": dt.tzname() or tz,
        "utc_offset": dt.strftime("%z"),
    }


BIG_STYLES = ("auto", "thin", "line", "double", "solid")  # render.bignum.STYLES


class ClockWidget:
    """Time, date and zone, centred. Options: ``seconds`` (bool, default true), ``date`` (bool, default true: date
    and zone lines when there is room), ``size`` (``auto`` | ``small`` | ``large``, default auto) and ``style``
    (``auto`` | ``thin`` | ``line`` | ``double`` | ``solid``, default auto: thin segment digits where the font has
    half blocks, box-drawing lines on a stock console font; ``solid`` is the chunky block font).

    ``auto`` draws big digits (``render.bignum``) at the largest size that fits the box, dropping the seconds
    (unless ``seconds`` is set explicitly) when that makes them at least twice as big or makes big digits fit at all,
    and plain text when even the smallest big digits do not fit.
    ``large`` is the same without dropping the seconds, ``small`` always uses the smallest big digits.
    The console cannot mix font sizes (docs/architecture.md 17.4); this is character art."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.seconds = bool(o.get("seconds", True))
        self.seconds_set = "seconds" in o  # an explicit ``seconds: true`` is never dropped by ``size: auto``
        self.date = bool(o.get("date", True))
        size = str(o.get("size", "auto"))
        self.size = size if size in ("auto", "small", "large") else "auto"
        style = str(o.get("style", "auto"))
        self.style = style if style in BIG_STYLES else "auto"

    def _scale(self, t_full: str, t_hm: str, canvas: Canvas, caps: TermProfile) -> tuple[str, int]:
        g = caps.glyphs
        cap = 1 if self.size == "small" else 32
        t = t_full if self.seconds else t_hm
        k = fit_scale(t, canvas.w, canvas.h, g, cap, self.style)
        if self.size == "auto" and self.seconds and not self.seconds_set:
            k2 = fit_scale(t_hm, canvas.w, canvas.h, g, cap, self.style)
            if k2 >= max(1, 2 * k):  # twice as big, or big digits instead of plain text
                t, k = t_hm, k2
        return t, k

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "time" not in f:
            canvas.text(0, 0, "no time yet", C_GREY)
            return
        date = f"{f['weekday']} {f['date']}"
        zone = f["tz_abbr"]
        t, k = self._scale(f["time"], f["time_hm"], canvas, caps)
        if k:
            bw, bh = big_size(t, caps.glyphs, k, self.style)
            extra = [date, zone] if self.date else []
            spare = canvas.h - bh
            # a blank row between the digits and the text below them, then one row per text line
            n = min(len(extra), max(0, spare - 1))
            extra = extra[:n]
            total = bh + (1 + n if n else 0)
            top = max(0, (canvas.h - total) // 2)
            big_number(canvas, max(0, (canvas.w - bw) // 2), top, t, C_WHITE, k, style=self.style)
            for i, s in enumerate(extra):
                canvas.text(max(0, (canvas.w - len(s)) // 2), top + bh + 1 + i, s, C_GREY, max_w=canvas.w)
            return
        t = f["time"] if self.seconds else f["time_hm"]
        lines = [(t, C_WHITE, True)]
        if canvas.h >= 2 and self.date:
            lines.append((date, C_GREY, False))
        if canvas.h >= 3 and self.date:
            lines.append((zone, C_GREY, False))
        top = max(0, (canvas.h - len(lines)) // 2)
        for i, (s, fg, bold) in enumerate(lines):
            canvas.text(max(0, (canvas.w - len(s)) // 2), top + i, s, fg, bold=bold, max_w=canvas.w)


class ClockPlugin(Plugin):
    api = 1
    name = "clock"
    default_interval = 1.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "timezone": {"type": "string", "minLength": 1, "title": "Time zone", "format": "timezone",
                         "default": "UTC", "description": "IANA name, e.g. Europe/Berlin"},
        },
    }
    widgets = {"clock": ClockWidget, "big": ClockWidget}  # ``clock.big`` (design 17.7) is the same widget

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def poll(self, ctx: Context) -> Snapshot:
        tz = str(ctx.config.get("timezone") or "UTC")
        return Snapshot(facts=clock_facts(self._now(), tz))


# page editor sizes in characters (docs/plugins.md, size_hints)
ClockWidget.size_hints = SizeHints((16, 3), (30, 6), (80, 16), "both")
