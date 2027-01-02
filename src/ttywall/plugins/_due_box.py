"""The picture of the ``due_dates.list`` box (#993): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/duedates.py``; the values come from ``render/duemodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import duemodel as M


class DuePicture:
    """Mixin of the list widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    pixel_min = (40, 8)     # cells inside the border; smaller boxes keep the text

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._model: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._model = M.model(view, now)
        return None if self._model.reason else self._model

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.duedates import box_picture

        return box_picture(self._model or M.model(view, now), w, h)
