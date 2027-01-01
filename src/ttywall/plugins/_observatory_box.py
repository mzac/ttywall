"""The pictures of the ``observatory.guiding`` and ``observatory.pointing`` boxes (#802): the ``PixelBox`` half of the
widgets, drawn on graphics displays (``render/gfx/observatory.py``; the values come from ``render/obsmodel.py``).
Watch only."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from ttywall.render import obsmodel

HOUR_FORMATS = ("24h", "12h")


def _model(view: Any, env: Any, now: float, hour_format: str) -> Any:
    return obsmodel.build(view, now, tz=env.timezone, hour_format=hour_format, source=env.source)


def _known(view: Any) -> bool:
    """There is something to draw, or to say that it cannot be known (old data)."""
    return view.status.last_ok is not None and any(str(k).startswith("adapters.") for k in view.facts)


class PixelGuiding:
    """Mixin of the guiding widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    pixel_min = (48, 14)    # cells inside the border; smaller boxes keep the text, which is easier to read there

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def _guiding(self, view: Any, env: Any, now: float) -> tuple[str, Any, bool]:
        m = _model(view, env, now, "24h")
        g = m.guide
        if g.lost_for is not None:      # no finer than the picture writes it
            g = replace(g, lost_for=g.lost_for // 5 * 5)
        return m.reason, g, m.mount is not None and m.mount.state == "slewing"

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or not _known(view):
            return None
        self._model = self._guiding(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.observatory import guiding_picture

        return guiding_picture(*(self._model or self._guiding(view, env, now)), w, h)


class PixelPointing:
    """Mixin of the pointing widget. Options read: ``pixels``, ``east``, ``stars``, ``hour_format``. The stars and the
    target's path come from the tilt of the sky, which one pointing of a tracking mount tells."""

    pixel_min = (48, 14)
    east_left: bool

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"
        self.stars = bool(o.get("stars", True))
        self.hour_format = o.get("hour_format") if o.get("hour_format") in HOUR_FORMATS else "24h"
        self._model: Any = None

    def _pointing(self, view: Any, env: Any, now: float) -> tuple[str, Any, Any]:
        from ttywall.render.gfx.observatory import SkyTracker, fine

        m = fine(_model(view, env, now, self.hour_format))
        sky = SkyTracker().update(m, now, view.status.last_ok)
        if sky is not None:         # whole degrees: a box has no memory to hold the tilt still against rounding
            sky = float(round(sky[0])), sky[1]
        return m.reason, m.mount, sky

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off" or not _known(view):
            return None
        self._model = self._pointing(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.observatory import pointing_picture

        return pointing_picture(*(self._model or self._pointing(view, env, now)), w, h,
                                east_left=self.east_left, stars=self.stars)
