"""The picture of the ``satellites.sky`` box (#744): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/satellites.py``; the values come from ``render/satmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import satmodel


class PixelSky:
    """Mixin of the sky widget: ``pixel_state`` and ``render_pixels``. Options read: ``pixels``, ``hour_format``."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self.hour_format = "12h" if o.get("hour_format") == "12h" else "24h"
        self._model: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = self._read(view, env, now)
        return self._model

    def _read(self, view: Any, env: Any, now: float) -> Any:
        m = satmodel.model(view, now, tz=env.timezone, hour_format=self.hour_format)
        return satmodel.boxed(m)

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.satellites import box_picture

        return box_picture(self._model or self._read(view, env, now), w, h)
