"""The picture of the ``hazards.space`` box (#898): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/spacebox.py``; the values come from ``render/spacemodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import spacemodel


class PixelSpace:
    """Mixin of the space weather widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    pixel_min = (48, 9)     # cells inside the border; smaller boxes keep the text

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = spacemodel.model(view, now)
        return self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.spacebox import box_picture

        return box_picture(self._model or spacemodel.model(view, now), w, h)
