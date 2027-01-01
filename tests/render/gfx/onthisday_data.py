"""Synthetic data for the "on this day" page (#807): invented events of an invented town, as a ``SourceView``."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView

NOW = datetime(2026, 10, 4, 10, 29, 10, tzinfo=timezone.utc).timestamp()   # the third entry is up (1957)

EVENTS = [
    (1582, "Exampleton's market hall is finished, with a bell that still rings at noon on Fridays."),
    (1883, "The night train from Exampleton to the coast leaves on its first journey."),
    (1957, "The first radio telescope of Exampleton hears its first signal, a faint hiss from the Sun."),
    (2004, "The Exampleton tramway opens its second line, from the old harbour to the observatory on the hill."),
]
ALSO = [(None, "holiday", "Town Library Day"), (None, "holiday", "Lantern Week begins"),
        (1895, "birth", "Ada Example, clockmaker")]


def entries(events=None) -> list[dict]:
    rows = [{"year": y, "kind": "event", "text": t} for y, t in (EVENTS if events is None else events)]
    return rows + [{"year": y, "kind": k, "text": t} for y, k, t in ALSO]


def view(now: float = NOW, *, state: SourceState = SourceState.FRESH, day: str = "2026-10-04", rows=None,
         rotate: int = 120, filtered: str = "calm") -> SourceView:
    facts = {"onthisday_date": day, "tz": "UTC", "language": "en", "entries": entries() if rows is None else rows,
             "filtered": filtered, "fetched": int(now - 10 * 3600), "rotate_seconds": rotate,
             "credit": "Wikipedia contributors", "licence": "CC BY-SA 4.0", "credit_required": True}
    return SourceView("onthisday", (), facts, SourceStatus(state=state, last_ok=now - 60), now)
