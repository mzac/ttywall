"""Parts shared by the uptime plugins (``kuma``, ``gatus``, ``healthchecks``): the monitor facts they publish and
the widgets. Internal to the built-ins, like ``_common``.

Facts: ``kind`` (kuma | gatus | healthchecks), ``total``, ``up``, ``down``, ``other`` (counts) and ``monitors``:
a list (worst first, at most ``MAX_LISTED``) of ``{name, state, detail}`` where ``state`` is one of
``down grace pending maintenance paused new up``.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, Item, Severity, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, C_CYAN, Cell, ProblemsWidget,
                                     Tile, draw_table, draw_tiles, fmt_num, notice)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_LISTED = 300
ORDER = {"down": 0, "grace": 1, "pending": 2, "maintenance": 3, "paused": 4, "new": 5, "up": 6}
FG = {"down": C_RED, "grace": C_YELLOW, "pending": C_CYAN, "maintenance": C_CYAN, "paused": C_GREY, "new": C_GREY,
      "up": C_GREEN}
WORD = {"down": "DOWN", "grace": "GRACE", "pending": "PEND", "maintenance": "MAINT", "paused": "PAUSED",
        "new": "NEW", "up": "UP"}


def monitor_items(kind: str, monitors: Sequence[Mapping[str, Any]], sev: Mapping[str, str],
                  now: float) -> tuple[list[Item], dict[str, Any]]:
    """Items (one per monitor, keys made unique) and facts for ``[{name, state, detail, [since]}]``.
    ``sev`` maps a state to a severity name; ``up`` is always ok."""
    items: list[Item] = []
    seen: dict[str, int] = {}
    listed: list[dict[str, str]] = []
    counts = {"up": 0, "down": 0}
    for m in monitors:
        name = str(m["name"])[:80] or "?"
        state = m["state"]
        seen[name] = seen.get(name, 0) + 1
        key = name if seen[name] == 1 else f"{name} #{seen[name]}"
        level = Severity.OK if state == "up" else Severity.parse(sev.get(state, "ok" if state == "new" else "warn"))
        items.append(Item(key, key, level, str(m.get("detail") or "")[:120], labels={"kind": kind, "state": state}))
        listed.append({"name": key, "state": state, "detail": str(m.get("detail") or "")[:60]})
        if state in counts:
            counts[state] += 1
    listed.sort(key=lambda m: (ORDER.get(m["state"], 9), m["name"].lower()))
    facts: dict[str, Any] = {"kind": kind, "total": len(items), "up": counts["up"], "down": counts["down"],
                             "other": len(items) - counts["up"] - counts["down"], "monitors": listed[:MAX_LISTED]}
    return items, facts


class SummaryWidget:
    """KPI blocks: how many monitors, up, down and in another state."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "total" not in f:
            notice(canvas, view, "no data")
            return
        down, other = f.get("down", 0), f.get("other", 0)
        tiles = [Tile("monitors", fmt_num(f["total"]), C_WHITE, str(f.get("kind", ""))),
                 Tile("up", fmt_num(f.get("up", 0)), C_GREEN, "all fine" if not down and not other else ""),
                 Tile("down", fmt_num(down), C_RED if down else C_GREEN, "needs attention" if down else "none")]
        if other or canvas.w >= 70:
            tiles.append(Tile("other", fmt_num(other), C_YELLOW if other else C_DIM, "grace, paused, pending"))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class MonitorsWidget:
    """Table of the monitors, worst first. Option ``max`` limits the rows, ``only_problems`` hides the fine ones."""

    COLUMNS = (Column("STATE", 5, 10), Column("NAME", 8, 9, max_width=40), Column("DETAIL", 10, 3))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        mons = view.facts.get("monitors")
        if not isinstance(mons, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            mons = [m for m in mons if m["state"] != "up"]
        if not mons:
            notice(canvas, view, "all up" if view.facts.get("total") else "nothing monitored")
            return
        if self.max:
            mons = mons[: self.max]
        rows = [(Cell(WORD.get(m["state"], m["state"].upper()), FG.get(m["state"], C_GREY), True),
                 Cell(m["name"], C_WHITE), Cell(m["detail"], C_GREY)) for m in mons]
        draw_table(canvas, self.COLUMNS, rows)


def widgets() -> dict[str, Any]:
    return {"summary": SummaryWidget, "monitors": MonitorsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
MonitorsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
