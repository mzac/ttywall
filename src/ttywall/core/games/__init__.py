"""Games on a display (#604): pure engines, no I/O. The key routing is in ``transport/keysession.py``, the drawing in
``render/gamewidget.py``. Part 1 is snake; a game is a page ``{"game": {"name": "snake", ...}}``."""
from __future__ import annotations

from typing import Any, Mapping

GAMES = ("snake",)


def normalise(game: Any, where: str = "game") -> dict[str, Any]:
    """The checked options of a page's ``game`` option. Raises ``ValueError`` naming the option."""
    if not isinstance(game, Mapping):
        raise ValueError(f"{where}: must be a mapping like {{name: snake}}")
    extra = sorted(set(game) - {"name", "speed", "walls"})
    if extra:
        raise ValueError(f"{where}: unknown option {', '.join(map(str, extra))} (known: name, speed, walls)")
    name = game.get("name")
    if name not in GAMES:
        raise ValueError(f"{where}.name: must be one of {', '.join(GAMES)}")
    speed = game.get("speed", 5)
    if isinstance(speed, bool) or not isinstance(speed, int) or not 1 <= speed <= 10:
        raise ValueError(f"{where}.speed: an integer from 1 to 10")
    walls = game.get("walls", True)
    if not isinstance(walls, bool):
        raise ValueError(f"{where}.walls: true or false")
    return {"name": name, "speed": speed, "walls": walls}
