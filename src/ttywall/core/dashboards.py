"""Dashboards, rotation and what a display shows right now (docs/architecture.md 17.1, 17.2, 17.4).

A dashboard is an ordered list of pages, rotation settings and a theme. A display is assigned one (or none: the
older ``pages`` + ``rotate`` of the display itself still work). What it shows *now* may differ from the assignment:
a command or a schedule sets a runtime override (``Store.display_state``) that the effective-value helpers here
read first. Pure functions over ``Config`` and ``Store``; no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from ttywall.core.keyboard import KeyBinding, parse_bindings
from ttywall.core.severity import Severity
from ttywall.core.pagescenes import PAGE_SCENES, sources_of
from ttywall.core.wxkinds import WX_KINDS
from ttywall.render.night import Look, look as night_look


class FrozenSpec(Mapping[str, Any]):
    """A read-only, hashable mapping (nested mappings frozen too): a KPI cell travels in ``HeaderInfo``, which is part
    of the viewer's render cache key and must hash (#11)."""

    __slots__ = ("_d", "_h")

    def __init__(self, doc: Mapping[str, Any]) -> None:
        self._d = {str(k): FrozenSpec(v) if isinstance(v, Mapping) else (tuple(v) if isinstance(v, list) else v)
                   for k, v in doc.items()}
        self._h = hash(tuple(sorted(self._d.items())))

    def __getitem__(self, k: str) -> Any:
        return self._d[k]

    def __iter__(self):
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __hash__(self) -> int:
        return self._h

    def __repr__(self) -> str:
        return f"FrozenSpec({self._d!r})"


@dataclass(frozen=True)
class Dashboard:
    id: str
    pages: tuple[str, ...]
    title: str = ""
    every: float = 0.0  # seconds per page; 0 = no rotation
    dwell: Mapping[str, float] = field(default_factory=dict)  # per-page override of ``every``
    rotate_pages: tuple[str, ...] | None = None  # the subset that rotates (the rest: on command only)
    hold_on_problem: bool = True
    theme: str | None = None
    screensaver: str | None = None  # #556: default saver style for displays showing this dashboard (their own style wins)
    keys: Mapping[str, KeyBinding] = field(default_factory=dict)  # custom keys (#155)
    goto_key: str | None = None  # another key for the go-to page list (#273)
    header: Mapping[str, Any] = field(default_factory=dict)  # #11: header clock overrides (clock/date/seconds/spinner)
    kpi: tuple[Mapping[str, Any], ...] = ()  # #11: KPI strip under the header, one value spec per cell (render/kpistrip.py)

    def rotation_pages(self) -> tuple[str, ...]:
        return self.rotate_pages if self.rotate_pages else self.pages

    def dwell_for(self, page: str) -> float:
        return float(self.dwell.get(page, self.every))


def parse_dashboard(did: str, doc: Mapping[str, Any], parse_duration) -> Dashboard:
    keys = _bindings(f"dashboards.{did}", doc.get("keys"))
    return Dashboard(
        id=did,
        pages=tuple(doc.get("pages", ())),
        title=str(doc.get("title") or ""),
        every=parse_duration(doc.get("every", 0)),
        dwell={p: parse_duration(v) for p, v in (doc.get("dwell") or {}).items()},
        rotate_pages=tuple(doc["rotate_pages"]) if doc.get("rotate_pages") else None,
        hold_on_problem=bool(doc.get("hold_on_problem", True)),
        theme=doc.get("theme"),
        screensaver=doc.get("screensaver"),
        header=dict(doc.get("header") or {}),
        kpi=tuple(FrozenSpec(k) for k in (doc.get("kpi") or ()) if isinstance(k, Mapping)),
        keys=keys,
        goto_key=_goto_key(f"dashboards.{did}", doc.get("goto_key"), keys),
    )


def _goto_key(where: str, raw: Any, keys: Mapping[str, Any]) -> str | None:
    from ttywall.core.keyboard import parse_goto_key

    try:
        return parse_goto_key(where, raw, keys)
    except ValueError as e:
        from ttywall.config import ConfigError

        raise ConfigError(str(e)) from None


def _bindings(where: str, raw: Any) -> dict[str, KeyBinding]:
    try:
        return parse_bindings(where, raw)
    except ValueError as e:
        from ttywall.config import ConfigError  # config imports this module: a late import

        raise ConfigError(str(e)) from None


# ---- what a display shows now ------------------------------------------------------------------------------


def effective_dashboard(config: Any, state: Mapping[str, Any], display_id: str) -> Dashboard | None:
    """The dashboard in force: a command's or schedule's override, else the display's assignment."""
    d = config.displays.get(display_id)
    for name in (state.get("dashboard"), d.dashboard if d else None):
        if name and name in config.dashboards:
            return config.dashboards[name]
    return None


def effective_theme_name(config: Any, state: Mapping[str, Any], display_id: str) -> str | None:
    """Override (command, schedule) > the display's own theme > the dashboard's theme > the server default."""
    d = config.displays.get(display_id)
    dash = effective_dashboard(config, state, display_id)
    return state.get("theme") or (d.theme if d else None) or (dash.theme if dash else None) or config.theme


def effective_header(config: Any, state: Mapping[str, Any], display_id: str) -> dict[str, Any]:
    """Header clock settings (#11): the display's ``header`` over its dashboard's over ``general.header_*``."""
    d = config.displays.get(display_id)
    dash = effective_dashboard(config, state, display_id)
    out: dict[str, Any] = {"clock": config.header_clock, "date": config.header_date,
                           "seconds": config.header_seconds, "spinner": config.header_spinner}
    for layer in (dash.header if dash else {}, d.header if d else {}):
        out.update(layer)
    return out


def schedules_enabled(config: Any, state: Mapping[str, Any], display_id: str) -> bool:
    d = config.displays.get(display_id)
    return bool(state["schedules"]) if "schedules" in state else (d.schedules if d else True)


def _group_holds(store: Any, widget: str, sources: set[str]) -> bool:
    """A box of a group widget (render/layout.py ``group_members``) holds when any member source has a crit."""
    sid, _, wname = widget.partition(".")
    factories = getattr(store, "widget_factories", None)
    group = getattr(factories(sid).get(wname), "group", None) if factories else None
    if not group:
        return False
    return any(getattr(f, "group", None) == group for s in sources for f in factories(s).values())


def _value_sources(options: Any) -> set[str]:
    """Sources a core ``value`` box reads (render/valuewidget.py)."""
    if not isinstance(options, Mapping):
        return set()
    top = str(options.get("source") or "")
    specs = options.get("values") if isinstance(options.get("values"), list) else [options]
    return {str((s.get("source") if isinstance(s, Mapping) else None) or top) for s in specs}


def _weather_sources(widget: str, options: Any) -> set[str]:
    from ttywall.render.weatherwidgets import shown_sources

    return shown_sources(widget, options if isinstance(options, Mapping) else None)


def _backups_holds(store: Any, options: Any, sources: set[str]) -> bool:
    """A core ``backups`` box holds when it reads a source with a crit (every source when it names none)."""
    from ttywall.render.backupswidget import shown_sources

    named = shown_sources(options if isinstance(options, Mapping) else None)
    return bool((named or set(store.source_ids())) & sources)


def _template_sources(options: Any) -> set[str]:
    """Sources a core ``template`` box reads (core/template.py)."""
    from ttywall.core.template import referenced_sources

    text = options.get("text") if isinstance(options, Mapping) else None
    return referenced_sources(text) if isinstance(text, str) else set()


def _strip_holds(store: Any, options: Any, sources: set[str]) -> bool:
    """A core ``strip`` box holds when it shows a source with a crit (every source when it names none)."""
    from ttywall.render.stripwidget import shown_sources

    named = shown_sources(options if isinstance(options, Mapping) else None)
    return bool((named or set(store.source_ids())) & sources)


def holding_pages(store: Any, config: Any, pages: list[str]) -> list[str]:
    """Pages (in order) that hold an unacknowledged crit: a ``problems`` box while any crit is open, or a box
    of a source that has one. Used for hold-on-problem."""
    from ttywall.render.machinesmodel import row_sources

    crit = [p for p in store.problems() if p.severity is Severity.CRIT and not p.acked]
    if not crit:
        return []
    sources = {p.source_id for p in crit}
    out = []
    for name in pages:
        raw = config.pages.get(name) or {}
        g = raw.get("graphics")
        if isinstance(g, Mapping) and g.get("scene") in PAGE_SCENES and sources_of(g) & sources:
            out.append(name)                             # a source page (#742) is a box of its source
            continue
        for b in raw.get("boxes") or []:
            w = str(b.get("widget", ""))
            if w == "problems" or w.partition(".")[0] in sources or _group_holds(store, w, sources) \
                    or (w in ("wind", "trend", "suntimes", "forecast", "history", *WX_KINDS) and _weather_sources(w, b.get("options")) & sources) \
                    or (w == "value" and _value_sources(b.get("options")) & sources) \
                    or (w == "machines" and row_sources(b.get("options")) & sources) \
                    or (w == "template" and _template_sources(b.get("options")) & sources) \
                    or (w == "backups" and _backups_holds(store, b.get("options"), sources)) \
                    or (w == "strip" and _strip_holds(store, b.get("options"), sources)):
                out.append(name)
                break
    return out


def effective_mode(config: Any, state: Mapping[str, Any], display_id: str) -> str:
    """D26: ``text`` (the default) or ``graphics``: an override (command, MQTT) > the display's own setting."""
    d = config.displays.get(display_id)
    m = state.get("mode") or (d.mode if d else None)
    return m if m in ("text", "graphics") else "text"


def effective_look(config: Any, state: Mapping[str, Any], display_id: str) -> Look:
    """#799: night look and brightness: an override (command, schedule, key) > the display's own setting."""
    d = config.displays.get(display_id)
    night = state.get("night") or (d.night if d else None)
    brightness = state.get("brightness") if "brightness" in state else (d.brightness if d else None)
    return night_look(night, brightness)


def effective_vt_lock(config: Any, state: Mapping[str, Any], display_id: str) -> bool:
    """#272: refuse console switching on the display: an override (MQTT) > the display's own setting (default off)."""
    d = config.displays.get(display_id)
    return bool(state["lock_vt"]) if "lock_vt" in state else bool(d.lock_vt if d else False)


def effective_motion(config: Any, state: Mapping[str, Any], display_id: str) -> bool:
    """#562: pixel boxes may animate: an override (MQTT) > the display's own setting (default on)."""
    d = config.displays.get(display_id)
    return bool(state["motion"]) if "motion" in state else bool(d.motion if d else True)


def effective_bell(config: Any, state: Mapping[str, Any], display_id: str) -> str:
    """#135: ``off`` (the default), ``once`` or ``repeat``: an override (MQTT) > the display's own setting."""
    d = config.displays.get(display_id)
    b = state.get("bell") or (d.bell if d else None)
    return b if b in ("off", "once", "repeat") else "off"


def effective_bell_quiet(config: Any, state: Mapping[str, Any] | None, display_id: str) -> tuple[int, int, str] | None:
    """#442: the quiet hours (from, to minutes, mode) of a display: each of from, to and mode can be overridden
    (MQTT) over ``displays.<id>.bell_quiet``. Without both a start and an end there are none."""
    from ttywall.core.schedules import parse_hhmm

    d = config.displays.get(display_id)
    base = getattr(d, "bell_quiet", None) if d else None
    a, b, mode = base if base else (None, None, "off")
    st = state or {}
    try:
        if st.get("bell_quiet_from"):
            a = parse_hhmm(st["bell_quiet_from"])
        if st.get("bell_quiet_to"):
            b = parse_hhmm(st["bell_quiet_to"])
    except ValueError:
        pass
    if st.get("bell_quiet_mode") in ("off", "once"):
        mode = st["bell_quiet_mode"]
    return None if a is None or b is None else (a, b, mode)


def bell_quiet_now(config: Any, display_id: str, now: float, state: Mapping[str, Any] | None = None) -> str | None:
    """#256: the bell mode forced by the display's quiet hours right now (``off`` or ``once``), or None outside them.
    The window is in the server's time zone; an end at or before the start runs into the next day."""
    q = effective_bell_quiet(config, state, display_id)
    if not q:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        tz = ZoneInfo(getattr(config, "timezone", None) or "UTC")
    except Exception:  # noqa: BLE001 an unknown zone name: UTC
        tz = ZoneInfo("UTC")
    t = datetime.fromtimestamp(now, tz)
    m = t.hour * 60 + t.minute
    a, b, mode = q
    if a == b:
        return None
    inside = a <= m < b if a < b else (m >= a or m < b)
    return mode if inside else None


def page_graphics(config: Any, page: str) -> Mapping[str, Any] | None:
    """The ``graphics`` option of a page (D26), or None."""
    g = (config.pages.get(page) or {}).get("graphics")
    return g if isinstance(g, Mapping) else None


def page_min_size(config: Any, page: str) -> tuple[int, int]:
    ms = (config.pages.get(page) or {}).get("min_size") or {}
    return int(ms.get("cols", 0)), int(ms.get("rows", 0))


def page_fits(config: Any, page: str, cols: int, rows: int) -> bool:
    mc, mr = page_min_size(config, page)
    return cols >= mc and rows >= mr


# ---- console fonts (17.4) ----------------------------------------------------------------------------------

_TERMINUS_W = {12: 6, 14: 8, 16: 8, 18: 10, 20: 10, 22: 11, 24: 12, 28: 14, 32: 16}
FONT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _trailing_digits(s: str) -> str:
    i = len(s)
    while i and s[i - 1].isdecimal():
        i -= 1
    return s[i:]


def _font_num(name: str) -> tuple[int, int | None] | None:
    """The trailing ``H`` or ``HxW`` of a font name, parsed from the end in one pass (no regex: a long run of digits
    must not cost quadratic time)."""
    last = _trailing_digits(name)
    if not last:
        return None
    rest = name[:-len(last)]
    if rest.endswith("x"):
        first = _trailing_digits(rest[:-1])
        if first:
            return int(first), int(last)
    return int(last), None


def font_cell(name: str) -> tuple[int, int] | None:
    """(width, height) in pixels of a console font from its file name (``Uni2-Terminus16`` is 8x16,
    ``Uni2-Terminus24x12`` is 12 wide and 24 high), or None when the name does not say."""
    num = _font_num(name or "")
    if num is None:
        return None
    h, w0 = num
    if not 6 <= h <= 64:
        return None
    w = w0 if w0 is not None else _TERMINUS_W.get(h, (h + 1) // 2)
    return (w, h) if w >= 4 else None


def grid_for_font(pixels: tuple[int, int], font: str) -> tuple[int, int] | None:
    cell = font_cell(font)
    if cell is None:
        return None
    return pixels[0] // cell[0], pixels[1] // cell[1]
