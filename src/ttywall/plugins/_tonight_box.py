"""The picture of the ``sky.tonight`` box (#800): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/tonight.py``; the values come from ``render/tonightmodel.py``)."""
from __future__ import annotations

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
