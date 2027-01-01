"""Synthetic data for the rooms page (#811): an invented community centre on a Thursday afternoon, as a
``SourceView``."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView

NOW = datetime(2026, 11, 12, 14, 20, tzinfo=timezone.utc).timestamp()

ROOMS = [
    ("Main Hall", [("12:30", "13:30", "Lunch club"), ("13:30", "14:45", "Toddler music group"),
                   ("16:00", "18:00", "Badminton club"), ("19:00", "20:30", "Community choir")]),
    ("Studio 1", [("14:00", "15:00", "Yoga for beginners"), ("15:15", "16:15", "Pilates"),
                  ("17:00", "18:00", "Street dance"), ("18:30", "20:00", "Ballroom for all")]),
    ("Studio 2", [("15:30", "17:30", "Life drawing"), ("18:30", "19:30", "Tai chi")]),
    ("Workshop", [("13:00", "17:00", "Repair café"), ("18:00", "20:00", "Woodwork evening class")]),
    ("Meeting Room", [("12:30", "14:00", "Residents' association"), ("16:00", "17:30", "Homework club"),
                      ("19:00", "20:00", "Book group")]),
    ("Garden Café", [("14:00", "15:30", "Knit and natter"), ("17:30", "19:30", "Chess club")]),
]


def at(hm: str, day: int = 12) -> float:
    h, m = map(int, hm.split(":"))
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc).timestamp()


def item(room: int, n: int, start: float, end: float, title: str, *, allday: bool = False) -> Item:
    return Item(key=f"room/{room}/{n}/{int(start)}", title=title, severity=Severity.OK,
                labels={"kind": "event", "room": str(room), "start": str(int(start)), "end": str(int(end)),
                        "allday": "1" if allday else "", "tz": "UTC"})


def view(now: float = NOW, *, rooms=None, state: SourceState = SourceState.FRESH, stale: tuple[int, ...] = (),
         unread: tuple[int, ...] = (), notices=(), **facts) -> SourceView:
    """``stale`` / ``unread``: numbers of rooms whose feed failed; ``notices``: (room number, title) all day."""
    rooms = ROOMS if rooms is None else rooms
    items = [item(i, n, at(a), at(b), t) for i, (_, evs) in enumerate(rooms) if i not in unread
             for n, (a, b, t) in enumerate(evs)]
    items += [item(i, 900 + i, at("00:00"), at("00:00", 13), t, allday=True) for i, t in notices]
    f = {"rooms": [{"id": str(i), "name": name, "read": i not in unread, "stale": i in stale,
                    "since": int(now - (26 * 60 if i in stale else 120))} for i, (name, _) in enumerate(rooms)],
         "tz": "UTC", "free_text": "Free", "soon_minutes": 0, "allday": "notice", "fetched": int(now - 120), **facts}
    return SourceView("rooms", tuple(items), f, SourceStatus(state=state, last_ok=now - 120), now)
