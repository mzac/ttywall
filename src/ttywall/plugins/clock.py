"""clock plugin: time and date facts in a configured timezone, plus a widget."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ttywall.plugin_api import (Canvas, Context, Plugin, Snapshot, SourceView, TermProfile, big_number, big_size)
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import fit_best

C_WHITE = 15
C_GREY = 7


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown timezone {name!r}") from None


HOUR_FORMATS = ("24h", "12h")


def _h12(dt: datetime) -> tuple[str, str]:
    """(``9:05:12``, ``PM``): plain strings, no locale (``%p`` would follow the C library's locale)."""
    return f"{dt.hour % 12 or 12}{dt.strftime(':%M:%S')}", "AM" if dt.hour < 12 else "PM"


def to_12h(time_24: str) -> tuple[str, str]:
    """``21:05[:12]`` -> (``9:05[:12]``, ``PM``): hours 1-12 without a leading zero; 00:xx is 12 AM, 12:xx is 12 PM."""
    h = int(time_24[:2])
    return f"{h % 12 or 12}{time_24[2:]}", "AM" if h < 12 else "PM"


def clock_facts(now: float, tz: str = "UTC", hour_format: str = "24h") -> dict[str, Any]:
    """``time`` and ``time_hm`` follow ``hour_format`` (``12h`` adds a `` AM``/`` PM`` suffix); ``time_24``,
    ``time_12`` and ``ampm`` are always there."""
    dt = datetime.fromtimestamp(now, _zone(tz))
    t12, ampm = _h12(dt)
    twelve = hour_format == "12h"
    return {
        "epoch": int(now),
        "time": f"{t12} {ampm}" if twelve else dt.strftime("%H:%M:%S"),
        "time_hm": f"{t12[:-3]} {ampm}" if twelve else dt.strftime("%H:%M"),
        "time_24": dt.strftime("%H:%M:%S"),
        "time_12": f"{t12} {ampm}",
        "ampm": ampm,
        "hour_format": "12h" if twelve else "24h",
        "date": dt.strftime("%Y-%m-%d"),
        "weekday": dt.strftime("%A"),
        "tz": tz,
        "tz_abbr": dt.tzname() or tz,
        "utc_offset": dt.strftime("%z"),
    }


BIG_STYLES = ("auto", "bold", "thin", "line", "double", "solid")  # render.bignum.STYLES
FACES = ("digital", "analog")   # the pixel faces (#157); the text clock treats both as ``auto``
PIXELS = ("auto", "off")


class ClockWidget:
    """Time, date and zone, centred. Options: ``seconds`` (bool, default true), ``date`` (bool, default true: date
    and zone lines when there is room), ``size`` (``auto`` | ``small`` | ``large``, default auto) and ``style``
    (``auto`` | ``bold`` | ``thin`` | ``line`` | ``double`` | ``solid``, default auto: filled segment digits whose
    strokes grow with the size where the font has half blocks, the filled block font on a stock console font (it has
    the full block), box-drawing lines when even that does not fit or in 7-bit ASCII; ``thin`` keeps one-pixel
    strokes).

    ``auto`` draws big digits (``render.bignum``) at the largest size that fits the box, dropping the seconds
    (unless ``seconds`` is set explicitly) when that makes them at least twice as big or makes big digits fit at all,
    and plain text when even the smallest big digits do not fit.
    ``large`` is the same without dropping the seconds, ``small`` always uses the smallest big digits.
    The console cannot mix font sizes (docs/architecture.md 17.4); this is character art.

    On a graphics display whose client shows pixel boxes it is a ``PixelBox`` (#157): ``style`` ``digital`` (default
    there) or ``analog`` picks the face, ``pixels: off`` keeps the text clock."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "style": {"enum": [*FACES, *BIG_STYLES], "default": "auto", "title": "Style",
                  "description": "digital or analog: the face drawn in pixels on graphics displays (the text clock "
                                 "draws both as auto); auto, bold, thin, line, double, solid: text digit styles"},
        "pixels": {"enum": list(PIXELS), "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"},
        "seconds": {"type": "boolean", "default": True, "title": "Seconds"},
        "date": {"type": "boolean", "default": True, "title": "Date and zone lines"},
        "size": {"enum": ["auto", "small", "large"], "default": "auto", "title": "Size (text clock)"},
        "hour_format": {"enum": ["inherit", *HOUR_FORMATS], "default": "inherit", "title": "Hours",
                        "description": "inherit: the source's hour format"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.seconds = bool(o.get("seconds", True))
        self.seconds_set = "seconds" in o  # an explicit ``seconds: true`` is never dropped by ``size: auto``
        self.date = bool(o.get("date", True))
        size = str(o.get("size", "auto"))
        self.size = size if size in ("auto", "small", "large") else "auto"
        style = str(o.get("style", "auto"))
        self.face = "analog" if style == "analog" else "digital"   # pixel face (graphics displays only)
        self.style = style if style in BIG_STYLES else "auto"      # text style: digital/analog mean ``auto`` there
        px = o.get("pixels", "auto")
        px = "off" if px is False else str(px)  # YAML reads an unquoted ``off`` as false
        self.pixels = px if px in PIXELS else "auto"
        hf = str(o.get("hour_format", "inherit"))
        self.hour_format = hf if hf in ("inherit", *HOUR_FORMATS) else "inherit"

    def _times(self, f: Mapping[str, Any]) -> tuple[str, str, str]:
        """(time with seconds, time without, AM/PM or ``""``) in the format in force: the box's option, else the
        source's. 12h digits have no leading zero; the hour is padded with a space so it stays right-aligned."""
        hf = self.hour_format if self.hour_format != "inherit" else str(f.get("hour_format", "24h"))
        t24 = str(f.get("time_24") or f["time"])
        if hf != "12h":
            return t24, t24[:5], ""
        t12, ampm = to_12h(t24)
        if len(t12) < len(t24):
            t12 = " " + t12  # 9:59 -> 10:00 keeps the minutes where they are
        return t12, t12[:-3], ampm

    # -- pixels (#157): a PixelBox on graphics displays; everywhere else ``render`` above is used
    def pixel_state(self, view: SourceView, env: Any, now: float) -> Any:
        f = view.facts
        if self.pixels == "off" or "time" not in f:
            return None
        full, hm, ampm = self._times(f)
        t = full if self.seconds else hm
        # the picture is a function of this token alone (the second shown, the date, the options and the colours)
        return (self.face, t, ampm, self.date, f.get("date"), f.get("weekday"), f.get("tz_abbr"), env.fg, env.bg, env.accent)

    def render_pixels(self, view: SourceView, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import clockface

        f = view.facts
        full, hm, ampm = self._times(f)
        t24 = str(f.get("time_24") or f["time"])
        fg, bg, accent = env.fg, env.bg, env.accent
        dim = clockface.mix(fg, bg, 0.45)
        lines = [f"{f['weekday']} {f['date']}", str(f["tz_abbr"])] if self.date else []
        if self.face == "analog":
            try:
                hh, mm, ss = int(t24[0:2]), int(t24[3:5]), int(t24[6:8])
            except ValueError:
                hh = mm = ss = 0
            shown = full if self.seconds else hm
            txt = f"{shown.strip()} {ampm}".strip()
            return clockface.analog(w, h, hh, mm, ss if self.seconds else None, txt, lines[0] if lines else "", fg, bg, dim, accent)
        if self.seconds:
            main, secs = full[:-3], full[-3:]
        else:
            main, secs = hm, ""
        return clockface.digital(w, h, main, secs, ampm, lines, fg, bg, dim, accent)

    def _scale(self, t_full: str, t_hm: str, canvas: Canvas, caps: TermProfile,
               mark: int = 0) -> tuple[str, int, str]:
        g = caps.glyphs
        cap = 1 if self.size == "small" else 32
        t = t_full if self.seconds else t_hm
        w = canvas.w - mark  # room for the AM/PM marker beside the digits
        k, style = fit_best(t, w, canvas.h, g, cap, self.style)
        if self.size == "auto" and self.seconds and not self.seconds_set:
            k2, style2 = fit_best(t_hm, w, canvas.h, g, cap, self.style)
            if k2 >= max(1, 2 * k):  # twice as big, or big digits instead of plain text
                t, k, style = t_hm, k2, style2
        return t, k, style

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "time" not in f:
            canvas.text(0, 0, "no time yet", C_GREY)
            return
        date = f"{f['weekday']} {f['date']}"
        zone = f["tz_abbr"]
        full, hm, ampm = self._times(f)
        # 12h: size and place the digits as if the hour had two digits ("10"-"12"), so 9:59 -> 10:00 keeps the scale
        # and the minutes where they are (a blank is narrower than a digit in the big styles)
        rfull, rhm = full.replace(" ", "1"), hm.replace(" ", "1")
        t, k, style = self._scale(rfull, rhm, canvas, caps, 3 if ampm else 0)
        if not k and ampm:
            t, k, style = self._scale(rfull, rhm, canvas, caps)
        if k:
            bw, bh = big_size(t, caps.glyphs, k, style)
            shown = (full if t == rfull else hm).lstrip()
            shift = bw - big_size(shown, caps.glyphs, k, style)[0]  # right-aligned in the two-digit box
            beside = bool(ampm) and bw + 3 <= canvas.w
            extra = [date, zone] if self.date else []
            if ampm and not beside:  # no room beside the digits: the marker leads the line under them
                extra = [ampm, *extra]
            if beside:
                bw += 3
            spare = canvas.h - bh
            # a blank row between the digits and the text below them, then one row per text line
            n = min(len(extra), max(0, spare - 1))
            extra = extra[:n]
            total = bh + (1 + n if n else 0)
            top = max(0, (canvas.h - total) // 2)
            x0 = max(0, (canvas.w - bw) // 2)
            big_number(canvas, x0 + shift, top, shown, C_WHITE, k, style=style)
            if beside:  # small text on the last row of the digits, one blank column after them
                canvas.text(x0 + bw - 2, top + bh - 1, ampm, C_GREY, bold=True)
            for i, s in enumerate(extra):
                canvas.text(max(0, (canvas.w - len(s)) // 2), top + bh + 1 + i, s, C_GREY, max_w=canvas.w)
            return
        t = (full if self.seconds else hm).strip()
        t = f"{t} {ampm}" if ampm else t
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
    category = "builtin"
    summary = "Time and date as a clock box."
    keywords = ('time', 'date', 'timezone')
    default_interval = 1.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "hour_format": {"type": "string", "enum": list(HOUR_FORMATS), "default": "24h", "title": "Hours",
                            "description": "24h (14:05) or 12h (2:05 PM); a clock box can override it"},
            "timezone": {"type": "string", "minLength": 1, "title": "Time zone", "format": "timezone",
                         "default": "UTC", "description": "IANA name, e.g. Europe/Berlin"},
        },
    }
    widgets = {"clock": ClockWidget, "big": ClockWidget}  # ``clock.big`` (design 17.7) is the same widget

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def poll(self, ctx: Context) -> Snapshot:
        tz = str(ctx.config.get("timezone") or "UTC")
        hf = str(ctx.config.get("hour_format") or "24h")
        return Snapshot(facts=clock_facts(self._now(), tz, hf if hf in HOUR_FORMATS else "24h"))


# page editor sizes in characters (docs/plugins.md, size_hints)
ClockWidget.size_hints = SizeHints((16, 3), (30, 6), (80, 16), "both")
