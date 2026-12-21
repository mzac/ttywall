"""Games on a display (#604): pure engines, no I/O. The key routing is in ``transport/keysession.py``, the drawing in
``render/gamewidget.py``. Snake, paddle ball and maze chase; a game is a page ``{"game": {"name": "snake", ...}}``."""
from __future__ import annotations

from typing import Any, Mapping

GAMES = ("snake", "paddle", "maze")
_OPTIONS = {"snake": ("speed", "walls"), "paddle": ("speed", "players", "skill", "points"),
            "maze": ("speed", "guards", "lives")}


def normalise(game: Any, where: str = "game") -> dict[str, Any]:
    """The checked options of a page's ``game`` option. Raises ``ValueError`` naming the option."""
    if not isinstance(game, Mapping):
        raise ValueError(f"{where}: must be a mapping like {{name: snake}}")
    name = game.get("name")
    if name not in GAMES:
        raise ValueError(f"{where}.name: must be one of {', '.join(GAMES)}")
    known = ("name", *_OPTIONS[name])
    extra = sorted(set(game) - set(known), key=str)
    if extra:
        raise ValueError(f"{where}: unknown option {', '.join(map(str, extra))} (known for {name}: {', '.join(known)})")

    def whole(key: str, default: int, lo: int, hi: int) -> int:
        v = game.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"{where}.{key}: an integer from {lo} to {hi}")
        return v

    speed = whole("speed", 5, 1, 10)
    if name == "paddle":
        players = game.get("players", 1)
        if isinstance(players, bool) or players not in (1, 2):
            raise ValueError(f"{where}.players: 1 (against the computer) or 2")
        return {"name": name, "speed": speed, "players": players, "skill": whole("skill", 5, 1, 10),
                "points": whole("points", 7, 1, 21)}
    if name == "maze":
        return {"name": name, "speed": speed, "guards": whole("guards", 2, 1, 5), "lives": whole("lives", 3, 1, 5)}
    walls = game.get("walls", True)
    if not isinstance(walls, bool):
        raise ValueError(f"{where}.walls: true or false")
    return {"name": name, "speed": speed, "walls": walls}
