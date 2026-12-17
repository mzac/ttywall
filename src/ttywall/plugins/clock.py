"""clock plugin: time and date facts in a configured timezone, plus a widget."""

from __future__ import annotations

from ttywall.plugin_api import SizeHints

import time
from datetime import datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ttywall.plugin_api import Canvas, Context, Plugin, Snapshot, SourceView, TermProfile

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


class ClockWidget:
    """Time on the first row, date below it; centred. Options: ``seconds`` (bool, default true)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.seconds = bool((options or {}).get("seconds", True))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "time" not in f:
            canvas.text(0, 0, "no time yet", C_GREY)
            return
        t = f["time"] if self.seconds else f["time_hm"]
        date = f"{f['weekday']} {f['date']}"
        zone = f["tz_abbr"]
        lines = [(t, C_WHITE, True)]
        if canvas.h >= 2:
            lines.append((date, C_GREY, False))
        if canvas.h >= 3:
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
    widgets = {"clock": ClockWidget}

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def poll(self, ctx: Context) -> Snapshot:
        tz = str(ctx.config.get("timezone") or "UTC")
        return Snapshot(facts=clock_facts(self._now(), tz))


# page editor sizes in characters (docs/plugins.md, size_hints)
ClockWidget.size_hints = SizeHints((16, 3), (30, 6), (80, 16), "both")
