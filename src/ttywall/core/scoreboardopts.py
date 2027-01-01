"""Options of the scoreboard page (#813): ``graphics: {scene: scoreboard, source, board, title, tz, hour_format,
alerts, operator, hold}``. The match itself belongs to the board. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a board source")
    board = g.get("board", "")
    if not isinstance(board, str) or len(board) > 40:
        raise ValueError(f"{where}.board: the id of a scoreboard")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    return {"source": src.strip(), "board": board.strip(), "title": " ".join(title.split()), "tz": tz,
            "hour_format": hf, "alerts": bool(g.get("alerts", True)), "operator": bool(g.get("operator", True)),
            "hold": bool(g.get("hold", True))}


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    return {"board": o["board"]} if o.get("board") else {}
