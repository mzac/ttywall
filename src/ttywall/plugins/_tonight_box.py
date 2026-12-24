"""The pictures of the ``sky.tonight`` (#800), ``sky.altitude`` (#893) and ``sky.planets`` (#897) boxes: the
``PixelBox`` half of the widgets, drawn on graphics displays (``render/gfx/tonight.py``; the values come from ``render/tonightmodel.py``)."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from ttywall.render import tonightmodel


class PixelTonight:
    """Mixin of the tonight widget: ``pixel_state`` and ``render_pixels``. Options read: ``pixels``, ``hour_format``."""

    hour_format = "inherit"

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def _build(self, view: Any, env: Any, now: float) -> Any:
        hf = self.hour_format if self.hour_format in ("24h", "12h") else str(view.facts.get("hour_format") or "24h")
        return tonightmodel.build(view, now, server_tz=env.timezone, hour_format=hf)

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or "night_start" not in view.facts:
            return None
        self._model = self._build(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.tonight import box_picture

        return box_picture(self._model or self._build(view, env, now), w, h)


NOW_STEP = 120      # seconds: the line for now moves about two pixels in that time on a full-width box


def _axis_model(m: Any, now: float, **extra: Any) -> Any:
    """``m`` cut down to the night's time axis, the line for now moving every ``NOW_STEP``."""
    step = int(now // NOW_STEP) * NOW_STEP
    return tonightmodel.Model(
        clock="", weekday="", date="", tz=m.tz, twelve=m.twelve, live=m.live,
        now=step if m.t0 <= step <= m.t1 else m.t0 - NOW_STEP,      # off the axis: no line, nothing to redraw
        t0=m.t0, t1=m.t1, levels=m.levels, dark=m.dark, dark_kind=m.dark_kind, min_alt=m.min_alt, ticks=m.ticks,
        **extra)


def _note(m: Any, view: Any) -> str:
    notes = []
    if not m.dark:
        notes.append("No darkness tonight")
    elif m.dark_kind == "nautical" and view.facts.get("dark_wanted") == "astronomical":
        notes.append("No astronomical darkness: nautical only")
    if not m.live:
        notes.append("old data")
    return "  ·  ".join(notes)


class PixelAltitude(PixelTonight):
    """Mixin of the altitude widget. Options read: ``pixels``, ``hour_format``; the curves are ``curve_targets``, as in
    the text. The token is the model cut down to what the picture shows, so it changes only with the picture."""

    pixel_min = (36, 8)     # cells inside the border; smaller boxes keep the text

    def curve_targets(self, facts: Mapping[str, Any]) -> list[Any]:
        raise NotImplementedError

    def _altitude(self, view: Any, env: Any, now: float) -> tuple[Any, str]:
        m = self._build(view, env, now)
        if m.reason:
            return replace(m, clock="", weekday="", date="", now=0), ""
        series = tonightmodel.altitude_series(view.facts, [t["id"] for t in self.curve_targets(view.facts)])
        return _axis_model(m, now, series=series), _note(m, view)

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or "night_start" not in view.facts or not self.curve_targets(view.facts):
            return None
        self._model = self._altitude(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.tonight import altitude_picture

        model, note = self._model or self._altitude(view, env, now)
        return altitude_picture(model, w, h, note)


class PixelPlanets(PixelTonight):
    """Mixin of the planets widget. Options read: ``pixels``, ``hour_format``."""

    pixel_min = (36, 8)

    def _planets(self, view: Any, env: Any, now: float) -> tuple[Any, ...]:
        m = self._build(view, env, now)
        if m.reason:
            return replace(m, clock="", weekday="", date="", now=0), (), (), ""
        return (_axis_model(m, now), tonightmodel.planet_rows(view.facts, m), tonightmodel.jupiter_moons(view.facts),
                _note(m, view))

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or "night_start" not in view.facts or not view.facts.get("planets"):
            return None
        self._model = self._planets(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.tonight import planets_picture

        model, planets, moons, note = self._model or self._planets(view, env, now)
        return planets_picture(model, planets, moons, w, h, note)
