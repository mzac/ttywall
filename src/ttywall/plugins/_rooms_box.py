"""The picture of the ``rooms.rooms`` box (#994): the ``PixelBox`` half of the widget, drawn on graphics displays
(``render/gfx/roomsbox.py``; the values come from ``render/roomsmodel.py``)."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.render import roomsmodel as M


class RoomsPicture:
    """Mixin of the rows widget: ``pixel_state`` and ``render_pixels``. Option read: ``pixels``."""

    pixel_min = (40, 8)     # cells inside the border; smaller boxes keep the text

    def init_pixels(self, o: Mapping[str, Any]) -> None:
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"  # YAML reads an unquoted ``off`` as false

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        if self.pixels == "off":
            return None
        board = M.board(view, now=float(int(now // 60) * 60))  # by the minute: nothing shown changes faster
        if board is None or not board.rows:
            return None
        return board, str(view.facts.get("time_format") or "24h")

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx.roomsbox import box_picture

        board, hf = self.pixel_state(view, env, now)
        return box_picture(board, w, h, hf)
