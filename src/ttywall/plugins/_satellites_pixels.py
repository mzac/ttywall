"""The pictures of the ``satellites.sky`` box (#744) and the ``satellites.passes`` box (#897): the ``PixelBox`` half of
the widgets, drawn on graphics displays (``render/gfx/satellites.py``; the values come from ``render/satmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import satmodel
from ttywall.render.satmodel import pass_time  # noqa: F401  (the text widgets write times the same way)


class PixelSky:
    """Mixin of the sky widget: ``pixel_state`` and ``render_pixels``. Options read: ``pixels``, ``hour_format``."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.hour_format = o.get("hour_format") if o.get("hour_format") in ("24h", "12h") else None   # None: the source's
        self._model: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._read(view, env, now)
        return self._model

    def _read(self, view: Any, env: Any, now: float) -> Any:
        hf = self.hour_format or satmodel.source_format(view) or "24h"
        m = satmodel.model(view, now, tz=env.timezone, hour_format=hf)
        return satmodel.boxed(m)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.satellites import box_picture

        return box_picture(self._model or self._read(view, env, now), w, h)


class PixelPasses:
    """Mixin of the passes widget. Options read: ``pixels``, ``max``, ``visible_only``; times in the source's
    ``time_format``, as in the text."""

    pixel_min = (30, 6)     # cells inside the border; smaller boxes keep the text
    max: int | None
    visible_only: bool

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"
        self._model: Any = None

    def _passes(self, view: Any, env: Any, now: float) -> Any:
        return satmodel.passes_box(view, now, tz=env.timezone, hour_format=satmodel.source_format(view) or "24h",
                                   most=self.max, visible_only=self.visible_only)

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._passes(view, env, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.satellites import passes_picture

        return passes_picture(self._model or self._passes(view, env, now), w, h)
