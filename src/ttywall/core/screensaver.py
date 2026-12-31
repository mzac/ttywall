"""Screensavers for displays (#89): the names, the per-display setting and what is in force.

The savers themselves are drawn by ``render/savers.py``; this module has no rendering so the config loader and the
controller can use it. Off by default.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

import jsonschema

SAVERS = ("rain", "starfield", "wireframe", "flyby", "bounce", "life", "pipes", "fire", "plasma", "maze", "aquarium", "clock", "fireworks", "snow", "boids", "polylines", "ant", "sort", "scribe", "orb")  # the built-in savers (savers.REGISTRY); "random" picks one each time a saver starts
STYLES = ("off",) + SAVERS + ("random",)
# A saver from outside (docs/screensavers.md "Your own saver") is named ``x-<name>``. The settings accept any such name,
# installed or not, so that removing one never makes the configuration invalid: the display then shows its dashboard.
EXTERNAL_PATTERN = r"^x-[a-z][a-z0-9_]{0,23}$"
_EXTERNAL_RE = re.compile(EXTERNAL_PATTERN)
_installed: dict[str, str] = {}  # style name -> title, filled by render/extsaver.py
_schemas: dict[str, dict] = {}  # style name -> the properties of its options (external savers that have some)
OPTION_TYPES = ("string", "integer", "number", "boolean")
MAX_OPTIONS, MAX_OPTION_TEXT = 16, 200
_OPTION_NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")
_OPTION_KEYS = {"type", "title", "description", "default", "enum", "minimum", "maximum", "maxLength"}
# the savers a display client can draw in pixels itself (#793, docs/wire.md 2.5a): all built-in ones; external ones are text
PIXEL_SAVERS = ("rain", "starfield", "wireframe", "bounce", "clock", "fireworks", "snow",
                "life", "pipes", "maze", "aquarium", "flyby", "boids", "polylines", "ant", "sort", "fire", "plasma", "scribe", "orb")
SPEEDS = {"slow": 0.5, "normal": 1.0, "fast": 2.0}
MIN_PIXEL_FPS, MAX_PIXEL_FPS, DEFAULT_PIXEL_FPS = 5, 60, 30
# "page:<name>" shows that page of the configuration while idle (#905), streamed like any page. Like an external saver it
# may name a page that does not exist (any more): the settings stay valid and the display shows its dashboard.
PAGE_PREFIX = "page:"
PAGE_PATTERN = r"^page:[^,\x00-\x1f\x7f]{1,100}$"
_PAGE_RE = re.compile(PAGE_PATTERN[1:-1])
MAX_OPEN = 100000  # the most open problems of a kind sent to a client
DEFAULT_AFTER = 10.0  # minutes without a problem or a key before a configured saver starts
FORCED_AFTER = 30.0  # seconds without a problem or a key before a saver started by command or schedule shows
MIN_FPS, MAX_FPS, DEFAULT_FPS = 1, 10, 5
DEFAULT_KBYTES = 32.0  # the most a saver may send to one display, kB/s (5 s average)
MIN_KBYTES, MAX_KBYTES = 4.0, 128.0
BLOCKERS = ("acked",)  # extra things that keep a saver away (blocked_by): acknowledged problems count too
INTERRUPTS = ("problem", "message", "key")  # what ends a showing saver (interrupt_on); default all three
MAX_PLAYLIST = 32
# interrupt_on as one choice (the MQTT select): label -> what it stands for
INTERRUPT_CHOICES: dict[str, tuple[str, ...]] = {
    ", ".join(c) or "nothing": c for n in (3, 2, 1, 0) for c in itertools.combinations(INTERRUPTS, n)}
ALL_SAVERS = "all"  # the playlist text that stands for an empty playlist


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
    options: dict = field(default_factory=dict, hash=False)  # external savers: {style: {option: value}}


def add_installed(style: str, title: str, options_schema: Mapping[str, Any] | None = None) -> None:
    _installed[style] = title
    props = dict((options_schema or {}).get("properties") or {})
    if props:
        _schemas[style] = json.loads(json.dumps(props))  # a copy: the saver cannot change what the web form shows
    else:
        _schemas.pop(style, None)


def remove_installed(style: str) -> None:
    _installed.pop(style, None)
    _schemas.pop(style, None)


def check_options_schema(schema: Any) -> str:
    """Why a saver's ``options_schema`` cannot be used ("" when it can): a flat object of at most 16 plain values, which
    is what the web form can show."""
    if not isinstance(schema, Mapping) or set(schema) - {"type", "properties", "additionalProperties"} \
            or schema.get("type", "object") != "object" or not isinstance(schema.get("properties", {}), Mapping):
        return 'options_schema is {"type": "object", "properties": {...}}'
    props = schema.get("properties", {})
    if len(props) > MAX_OPTIONS:
        return f"at most {MAX_OPTIONS} options"
    for name, spec in props.items():
        if not isinstance(name, str) or not _OPTION_NAME.fullmatch(name):
            return f"option {name!r}: a name is 1-24 of a-z, 0-9, _ and starts with a letter"
        if not isinstance(spec, Mapping) or set(spec) - _OPTION_KEYS or spec.get("type") not in OPTION_TYPES:
            return f"option {name}: give a type ({', '.join(OPTION_TYPES)}) and only {', '.join(sorted(_OPTION_KEYS))}"
        if not all(isinstance(spec.get(k, ""), str) for k in ("title", "description")):
            return f"option {name}: title and description are text"
        if "enum" in spec and not (isinstance(spec["enum"], (list, tuple)) and 0 < len(spec["enum"]) <= 64):
            return f"option {name}: enum is a list of 1-64 values"
        if "enum" in spec and spec["type"] == "boolean":
            return f"option {name}: a boolean has no enum"
        try:
            json.dumps(dict(spec), allow_nan=False)  # it is sent to the browser
        except (TypeError, ValueError):
            return f"option {name}: only plain JSON values"
        try:
            jsonschema.Draft202012Validator.check_schema(dict(spec))
        except jsonschema.SchemaError:
            return f"option {name}: not a valid JSON schema"
        for value in [*spec.get("enum", ()), *([spec["default"]] if "default" in spec else [])]:
            if _bad_value(spec, value):
                return f"option {name}: the default and the enum values must fit the option"
    return ""


def _bad_value(spec: Mapping[str, Any], value: Any) -> bool:
    if isinstance(value, float) and not math.isfinite(value):
        return True
    if isinstance(value, str) and len(value) > MAX_OPTION_TEXT:
        return True
    return not jsonschema.Draft202012Validator(dict(spec)).is_valid(value)


def option_schemas() -> dict[str, dict]:
    """For the web form: style -> {title, properties} of the installed savers that have options."""
    return {style: {"title": _installed.get(style, style), "properties": props} for style, props in sorted(_schemas.items())}


def option_values(style: str, raw: Any = None) -> tuple[dict[str, Any], list[str]]:
    """(what the saver is given: its defaults and the configured values that fit, what was wrong with the rest). Wrong
    values are left out, never fatal: a saver may change its options after they were saved."""
    props = _schemas.get(style, {})
    values = {name: int(spec["default"]) if spec["type"] == "integer" else spec["default"]
              for name, spec in props.items() if "default" in spec}
    bad: list[str] = []
    for name, value in (raw.items() if isinstance(raw, Mapping) else ()):
        if name not in props:
            bad.append(f"{style} has no option {str(name)[:30]!r}")
        elif _bad_value(props[name], value):
            bad.append(f"{style}: the value of {name} does not fit")
        else:
            values[name] = int(value) if props[name]["type"] == "integer" else value  # JSON schema takes 3.0 as an integer
    return values, bad


def installed() -> list[tuple[str, str]]:
    """(style, title) of the external savers of this server."""
    return sorted(_installed.items())


def available() -> tuple[str, ...]:
    """The savers this server can draw: the built-in ones and the installed external ones."""
    return SAVERS + tuple(sorted(_installed))


def page_of(style: Any) -> str | None:
    """The page a ``page:<name>`` style shows, else None."""
    return style[len(PAGE_PREFIX):] if isinstance(style, str) and _PAGE_RE.fullmatch(style) else None


def page_styles(pages: Mapping[str, Any]) -> tuple[str, ...]:
    """The ``page:<name>`` styles of the configured ``pages`` (name -> page document); game pages are not offered."""
    return tuple(PAGE_PREFIX + n for n, doc in pages.items()
                 if page_of(PAGE_PREFIX + n) and not (isinstance(doc, Mapping) and "game" in doc))


def styles(pages: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    """What a command may ask for: ``off``, a saver this server has, a page of ``pages``, or ``random``."""
    return ("off",) + available() + page_styles(pages or {}) + ("random",)


def is_saver(name: Any) -> bool:
    return isinstance(name, str) and (name in SAVERS or _EXTERNAL_RE.fullmatch(name) is not None or page_of(name) is not None)


def is_style(name: Any) -> bool:
    """What a setting may hold."""
    return name in ("off", "random") or is_saver(name)


_EXTERNAL_SCHEMA = {"type": "string", "pattern": EXTERNAL_PATTERN}
_PAGE_SCHEMA = {"type": "string", "pattern": PAGE_PATTERN}
STYLE_SCHEMA: dict[str, Any] = {"anyOf": [{"enum": list(STYLES)}, _EXTERNAL_SCHEMA, _PAGE_SCHEMA]}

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
        "playlist": {"type": "array", "items": {"anyOf": [{"enum": list(SAVERS)}, _EXTERNAL_SCHEMA, _PAGE_SCHEMA]}, "maxItems": MAX_PLAYLIST},
        "with_problems": {"type": "boolean"},
        "every": {"type": "number", "minimum": 0, "maximum": 1440},
        "speed": {"enum": list(SPEEDS)},
        "pixel_fps": {"type": "integer", "minimum": MIN_PIXEL_FPS, "maximum": MAX_PIXEL_FPS},
        # options of external savers; checked against the saver's own schema by the web API, since it may not be installed
        "options": {"type": "object", "maxProperties": MAX_PLAYLIST, "propertyNames": {"pattern": EXTERNAL_PATTERN},
                    "additionalProperties": {"type": "object", "maxProperties": MAX_OPTIONS, "additionalProperties": {
                        "type": ["string", "integer", "number", "boolean"], "maxLength": MAX_OPTION_TEXT}}},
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
        options={k: dict(v) for k, v in d.get("options", {}).items() if isinstance(v, Mapping)}
        if isinstance(d.get("options"), Mapping) else {},
    )


def _list(v: Any) -> list:
    return list(v) if isinstance(v, (list, tuple)) else []


def pick(cfg: ScreensaverConfig, seed: int, heavy: frozenset[str] = frozenset(),
         pages: frozenset[str] = frozenset()) -> str:
    """The saver a "random" style starts: from the playlist (else all savers), without heavy ones unless allowed.
    ``pages``: the ``page:`` styles the display can show now; they are picked only when the playlist names them."""
    every = available()
    light = [n for n in every if cfg.allow_heavy or n not in heavy]
    pool = [n for n in (cfg.playlist or every) if n in light or n in pages] or light or list(every)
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


def interrupt_label(interrupt_on: tuple[str, ...]) -> str:
    return ", ".join(x for x in INTERRUPTS if x in interrupt_on) or "nothing"


def parse_playlist(text: str, pages: Mapping[str, Any] | None = None) -> tuple[str, ...] | None:
    """``rain, snow`` -> the names (``all`` -> ()); None when a name is not a saver this server has (or a page of
    ``pages``)."""
    if text.strip() == ALL_SAVERS:
        return ()
    names = tuple(dict.fromkeys(x.strip() for x in text.split(",") if x.strip()))
    have = available() + page_styles(pages or {})
    return names if names and len(names) <= MAX_PLAYLIST and all(n in have for n in names) else None


def playlist_text(playlist: tuple[str, ...], limit: int = 255) -> str:
    """The playlist as ``parse_playlist`` reads it, with as many whole names as fit in ``limit`` characters."""
    out = ""
    for name in playlist:
        more = f"{out},{name}" if out else name
        if len(more) > limit:
            break
        out = more
    return out or ALL_SAVERS


def settings(config: Any, display_id: str, state: Mapping[str, Any] | None = None) -> ScreensaverConfig:
    """The saver options of a display; ``state`` (its runtime overrides, set by MQTT entities, #556) wins over the
    setting for ``after``, ``resume_after``, ``every``, ``allow_heavy``, ``interrupt_on``, ``playlist`` and
    ``blocked_by`` acked."""
    d = config.displays.get(display_id)
    cfg = d.screensaver if d else ScreensaverConfig()
    if not state:
        return cfg
    ch: dict[str, Any] = {}
    for key, name in (("ss_after", "after"), ("ss_resume_after", "resume_after"), ("ss_every", "every")):
        v = state.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1440:
            ch[name] = float(v)
    if "ss_blocked_acked" in state:
        rest = tuple(x for x in cfg.blocked_by if x != "acked")
        ch["blocked_by"] = rest + (("acked",) if state["ss_blocked_acked"] else ())
    if "ss_allow_heavy" in state:
        ch["allow_heavy"] = bool(state["ss_allow_heavy"])
    choice = state.get("ss_interrupt_on")
    if isinstance(choice, str) and choice in INTERRUPT_CHOICES:
        ch["interrupt_on"] = INTERRUPT_CHOICES[choice]
    text = state.get("ss_playlist")
    if isinstance(text, str):
        if text == ALL_SAVERS:
            ch["playlist"] = ()
        else:  # names only; ``pick`` skips a saver that is not installed any more
            ch["playlist"] = tuple(n for n in text.split(",") if is_saver(n))[:MAX_PLAYLIST]
    return replace(cfg, **ch) if ch else cfg
