"""Synthetic data of the Bike share page (#821): the invented system of the mockup."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import Item, SourceState, SourceStatus, SourceView

NOW = datetime(2026, 6, 16, 8, 34, tzinfo=timezone.utc).timestamp()


def _at(h: int, m: int) -> int:
    return int(datetime(2026, 6, 16, h, m, tzinfo=timezone.utc).timestamp())


def station(name: str, metres: int | None, walk: int | None, ebikes, bikes, docks, broken=0, mark="", since=None,
            trend=None) -> dict:
    return {"key": name.lower().replace(" ", "_"), "name": name, "bikes": None if bikes is None else bikes + (ebikes or 0),
            "ebikes": ebikes, "docks": docks, "broken": broken, "mark": mark, "since": since, "trend": trend,
            "reported": int(NOW) - 30, "metres": metres, "walk_min": walk}


def stations() -> list[dict]:
    return [station("Market Square", 140, 2, 2, 3, 17, 1, trend=[-9, _at(8, 0)]),
            station("Canal Bridge", 310, 4, 0, 0, 19, mark="empty", since=_at(8, 21)),
            station("Old Library", 420, 5, 3, 11, 13),
            station("Station Road", 560, 7, 2, 13, 0, mark="full", since=_at(8, 26)),
            station("Tannery Yard", 730, 9, 1, 8, 10, 2)]


def facts(rows: list[dict] | None = None, **extra) -> dict:
    return {"stations": stations() if rows is None else rows, "updated": int(NOW) - 40, "system": "Example Bikes",
            "credit": "Example Bikes", "licence": "CC0-1.0", "licence_url": "", "credit_required": False, **extra}


def view(state: SourceState = SourceState.FRESH, now: float = NOW, data: dict | None = None,
         items: tuple[Item, ...] = ()) -> SourceView:
    return SourceView("bikes", items, facts() if data is None else data,
                      SourceStatus(state=state, last_ok=now - 20), now)
