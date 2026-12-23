"""Screensavers for displays (#89): the names, the per-display setting and what is in force.

The savers themselves are drawn by ``render/savers.py``; this module has no rendering so the config loader and the
controller can use it. Off by default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

SAVERS = ("rain", "starfield", "wireframe", "flyby", "bounce", "life", "pipes", "fire", "plasma", "maze", "aquarium", "clock", "fireworks", "snow", "boids", "polylines", "ant", "sort")  # the built-in savers (savers.REGISTRY); "random" picks one each time a saver starts
STYLES = ("off",) + SAVERS + ("random",)
# A saver from outside (docs/screensavers.md "Your own saver") is named ``x-<name>``. The settings accept any such name,
# installed or not, so that removing one never makes the configuration invalid: the display then shows its dashboard.
EXTERNAL_PATTERN = r"^x-[a-z][a-z0-9_]{0,23}$"
_EXTERNAL_RE = re.compile(EXTERNAL_PATTERN)
_installed: dict[str, str] = {}  # style name -> title, filled by render/extsaver.py
# the savers a display client can draw in pixels itself (#793, docs/wire.md 2.5a); the others are always text
PIXEL_SAVERS = ("rain", "starfield", "wireframe", "bounce", "clock", "fireworks", "snow")
SPEEDS = {"slow": 0.5, "normal": 1.0, "fast": 2.0}
MIN_PIXEL_FPS, MAX_PIXEL_FPS, DEFAULT_PIXEL_FPS = 5, 60, 30
MAX_OPEN = 100000  # the most open problems of a kind sent to a client
DEFAULT_AFTER = 10.0  # minutes without a problem or a key before a configured saver starts
FORCED_AFTER = 30.0  # seconds without a problem or a key before a saver started by command or schedule shows
MIN_FPS, MAX_FPS, DEFAULT_FPS = 1, 10, 5
DEFAULT_KBYTES = 32.0  # the most a saver may send to one display, kB/s (5 s average)
MIN_KBYTES, MAX_KBYTES = 4.0, 128.0
BLOCKERS = ("acked",)  # extra things that keep a saver away (blocked_by): acknowledged problems count too
INTERRUPTS = ("problem", "message", "key")  # what ends a showing saver (interrupt_on); default all three
MAX_PLAYLIST = 32


@dataclass(frozen=True)
class ScreensaverConfig:
    style: str = "off"  # off | a saver name | random
    after: float = DEFAULT_AFTER  # minutes of quiet before it starts; 0 = only by command or schedule
    fps: int = DEFAULT_FPS
    max_kbytes: float = DEFAULT_KBYTES
    blocked_by: tuple[str, ...] = ()  # BLOCKERS: acknowledged problems keep it away as well
    interrupt_on: tuple[str, ...] = INTERRUPTS  # a showing saver ends on these only (a problem, a message, a key)
    resume_after: float = 0.0  # minutes of quiet after an interruption before it may start again; 0 = same as ``after``
    allow_heavy: bool = False  # savers marked heavy (fire, plasma) may be picked by "random"/the playlist
    playlist: tuple[str, ...] = ()  # style "random" picks from these (default: all savers)
    with_problems: bool = False  # open problems do not keep it away; only a new or worse one ends it (#792)
    every: float = 0.0  # minutes; with style "random" the saver changes this often while showing (0 = once per start)
    speed: str = "normal"  # SPEEDS: how fast things move, text and pixel savers alike (#793)
    pixel_fps: int = DEFAULT_PIXEL_FPS  # frames per second of a saver the client draws itself


def add_installed(style: str, title: str) -> None:
    _installed[style] = title


def remove_installed(style: str) -> None:
    _installed.pop(style, None)


def installed() -> list[tuple[str, str]]:
    """(style, title) of the external savers of this server."""
    return sorted(_installed.items())


def available() -> tuple[str, ...]:
    """The savers this server can draw: the built-in ones and the installed external ones."""
    return SAVERS + tuple(sorted(_installed))


def styles() -> tuple[str, ...]:
    """What a command may ask for: ``off``, a saver this server has, or ``random``."""
    return ("off",) + available() + ("random",)


def is_saver(name: Any) -> bool:
    return isinstance(name, str) and (name in SAVERS or _EXTERNAL_RE.fullmatch(name) is not None)


def is_style(name: Any) -> bool:
    """What a setting may hold."""
    return name in ("off", "random") or is_saver(name)


_EXTERNAL_SCHEMA = {"type": "string", "pattern": EXTERNAL_PATTERN}
STYLE_SCHEMA: dict[str, Any] = {"anyOf": [{"enum": list(STYLES)}, _EXTERNAL_SCHEMA]}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "style": STYLE_SCHEMA,
        "after": {"type": "number", "minimum": 0, "maximum": 1440},
        "fps": {"type": "integer", "minimum": MIN_FPS, "maximum": MAX_FPS},
        "max_kbytes": {"type": "number", "minimum": MIN_KBYTES, "maximum": MAX_KBYTES},
        "blocked_by": {"type": "array", "items": {"enum": list(BLOCKERS)}, "uniqueItems": True},
        "interrupt_on": {"type": "array", "items": {"enum": list(INTERRUPTS)}, "uniqueItems": True},
        "resume_after": {"type": "number", "minimum": 0, "maximum": 1440},
        "allow_heavy": {"type": "boolean"},
        "playlist": {"type": "array", "items": {"anyOf": [{"enum": list(SAVERS)}, _EXTERNAL_SCHEMA]}, "maxItems": MAX_PLAYLIST},
        "with_problems": {"type": "boolean"},
        "every": {"type": "number", "minimum": 0, "maximum": 1440},
        "speed": {"enum": list(SPEEDS)},
        "pixel_fps": {"type": "integer", "minimum": MIN_PIXEL_FPS, "maximum": MAX_PIXEL_FPS},
    },
}


def parse(raw: Any) -> ScreensaverConfig:
    d = raw if isinstance(raw, Mapping) else {}
    return ScreensaverConfig(
        style=str(d.get("style", "off")),
        after=float(d.get("after", DEFAULT_AFTER)),
        fps=int(d.get("fps", DEFAULT_FPS)),
        max_kbytes=float(d.get("max_kbytes", DEFAULT_KBYTES)),
        blocked_by=tuple(x for x in _list(d.get("blocked_by")) if x in BLOCKERS),
        interrupt_on=tuple(x for x in _list(d.get("interrupt_on", INTERRUPTS)) if x in INTERRUPTS),
        resume_after=float(d.get("resume_after", 0.0)),
        allow_heavy=bool(d.get("allow_heavy", False)),
        playlist=tuple(x for x in _list(d.get("playlist")) if is_saver(x))[:MAX_PLAYLIST],
        with_problems=bool(d.get("with_problems", False)),
        every=float(d.get("every", 0.0)),
        speed=str(d.get("speed", "normal")),
        pixel_fps=int(d.get("pixel_fps", DEFAULT_PIXEL_FPS)),
    )


def _list(v: Any) -> list:
    return list(v) if isinstance(v, (list, tuple)) else []


def pick(cfg: ScreensaverConfig, seed: int, heavy: frozenset[str] = frozenset()) -> str:
    """The saver a "random" style starts: from the playlist (else all savers), without heavy ones unless allowed."""
    every = available()
    light = [n for n in every if cfg.allow_heavy or n not in heavy]
    pool = [n for n in (cfg.playlist or every) if n in light] or light or list(every)
    return pool[seed % len(pool)]


def effective(config: Any, state: Mapping[str, Any], display_id: str) -> tuple[str, bool]:
    """(style, forced) in force on a display. A command, MQTT select or schedule (``state["screensaver"]``) wins
    over ``displays.<id>.screensaver.style``, which wins over ``dashboards.<id>.screensaver``; those start the saver after a short quiet time (``forced``), the
    configured style only after ``after`` minutes."""
    d = config.displays.get(display_id)
    o = state.get("screensaver")
    if is_style(o):
        return o, o != "off"
    own = d.screensaver.style if d else "off"
    if own == "off":  # a display that sets no saver takes its dashboard's (#556); "off" on a command still wins above
        from ttywall.core.dashboards import effective_dashboard

        dash = effective_dashboard(config, state, display_id)
        if dash is not None and is_style(dash.screensaver):
            return dash.screensaver, False
    return own, False


def settings(config: Any, display_id: str, state: Mapping[str, Any] | None = None) -> ScreensaverConfig:
    """The saver options of a display; ``state`` (its runtime overrides, set by MQTT entities, #556) wins over the
    setting for ``after``, ``resume_after`` and ``blocked_by`` acked."""
    d = config.displays.get(display_id)
    cfg = d.screensaver if d else ScreensaverConfig()
    if not state:
        return cfg
    ch: dict[str, Any] = {}
    for key, name in (("ss_after", "after"), ("ss_resume_after", "resume_after")):
        v = state.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1440:
            ch[name] = float(v)
    if "ss_blocked_acked" in state:
        rest = tuple(x for x in cfg.blocked_by if x != "acked")
        ch["blocked_by"] = rest + (("acked",) if state["ss_blocked_acked"] else ())
    return replace(cfg, **ch) if ch else cfg
