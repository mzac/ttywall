"""The picture of the ``starlink.status`` box (#746): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/starlink.py``; the values come from ``render/starlinkmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import starlinkmodel


class PixelStatus:
    """Mixin of the status widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false
        self._dish: Any = None

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        self._dish = starlinkmodel.dish(view, now, history=False)
        return self._dish

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.starlink import box_picture

        return box_picture(self._dish or starlinkmodel.dish(view, now, history=False), w, h)
