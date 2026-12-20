"""Screensavers for displays (#89): the names, the per-display setting and what is in force.

The savers themselves are drawn by ``render/savers.py``; this module has no rendering so the config loader and the
controller can use it. Off by default.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

SAVERS = ("rain", "starfield")  # the savers that exist; "random" picks one each time a saver starts
STYLES = ("off",) + SAVERS + ("random",)
DEFAULT_AFTER = 10.0  # minutes without a problem or a key before a configured saver starts
FORCED_AFTER = 30.0  # seconds without a problem or a key before a saver started by command or schedule shows
MIN_FPS, MAX_FPS, DEFAULT_FPS = 1, 10, 5
DEFAULT_KBYTES = 32.0  # the most a saver may send to one display, kB/s (5 s average)
MIN_KBYTES, MAX_KBYTES = 4.0, 128.0


@dataclass(frozen=True)
class ScreensaverConfig:
    style: str = "off"  # off | rain | starfield | random
    after: float = DEFAULT_AFTER  # minutes of quiet before it starts; 0 = only by command or schedule
    fps: int = DEFAULT_FPS
    max_kbytes: float = DEFAULT_KBYTES


SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "style": {"enum": list(STYLES)},
        "after": {"type": "number", "minimum": 0, "maximum": 1440},
        "fps": {"type": "integer", "minimum": MIN_FPS, "maximum": MAX_FPS},
        "max_kbytes": {"type": "number", "minimum": MIN_KBYTES, "maximum": MAX_KBYTES},
    },
}


def parse(raw: Any) -> ScreensaverConfig:
    d = raw if isinstance(raw, Mapping) else {}
    return ScreensaverConfig(
        style=str(d.get("style", "off")),
        after=float(d.get("after", DEFAULT_AFTER)),
        fps=int(d.get("fps", DEFAULT_FPS)),
        max_kbytes=float(d.get("max_kbytes", DEFAULT_KBYTES)),
    )


def effective(config: Any, state: Mapping[str, Any], display_id: str) -> tuple[str, bool]:
    """(style, forced) in force on a display. A command, MQTT select or schedule (``state["screensaver"]``) wins
    over ``displays.<id>.screensaver.style``; those start the saver after a short quiet time (``forced``), the
    configured style only after ``after`` minutes."""
    d = config.displays.get(display_id)
    o = state.get("screensaver")
    if o in STYLES:
        return o, o != "off"
    return (d.screensaver.style if d else "off"), False


def settings(config: Any, display_id: str) -> ScreensaverConfig:
    d = config.displays.get(display_id)
    return d.screensaver if d else ScreensaverConfig()
