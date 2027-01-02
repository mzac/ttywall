"""Synthetic data for the news page (#903): invented feeds and headlines on a Friday evening, as a ``SourceView``."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView

NOW = datetime(2027, 1, 1, 19, 41, 27, tzinfo=timezone.utc).timestamp()

FEEDS = [("World desk", "blue"), ("City news", "teal"), ("Science weekly", "violet"), ("Tech notes", "pink"),
         ("Trail club", "lime")]
# (feed, minutes ago, title, summary)
STORIES = [
    (0, 12, "Night trains return to the coast line after eleven years",
     "The first sleeper leaves on Friday evening with 180 berths. Tickets for the opening month sold out within a day, "
     "and the operator is already asking for a second set of carriages."),
    (1, 26, "Library to stay open until midnight during exams",
     "Students get the reading rooms and the café until twelve for three weeks."),
    (3, 41, "Open map project passes ten billion points", "Volunteers added the last billion in under a year."),
    (0, 65, "Fishing villages agree on a shared winter harbour", ""),
    (4, 110, "Ridge path reopens with a new footbridge", "The old bridge was lost in the autumn floods."),
    (1, 140, "Tram line 4 runs every six minutes from Monday", ""),
    (2, 190, "Deep-sea camera films a squid never seen alive", "The animal circled the lamp for four minutes."),
    (0, 270, "Island school wins prize for its rooftop garden", ""),
]
MORE = [(2, 330), (3, 360), (1, 390), (0, 450), (2, 510), (1, 560), (4, 610), (3, 640), (0, 660), (1, 700)]
LINK = "https://example.com/news/night-trains"
MINUTE = NOW - NOW % 60


def view(now: float = NOW, *, state: SourceState = SourceState.FRESH, stories=None, feeds=None,
         failed: tuple[int, ...] = (), tz: str = "UTC", time_format: str = "24h") -> SourceView:
    stories = STORIES if stories is None else stories
    feeds = FEEDS if feeds is None else feeds
    rows = [{"key": f"s{n}", "feed": i, "title": t, "summary": s, "link": LINK, "at": MINUTE - m * 60}
            for n, (i, m, t, s) in enumerate(stories)]
    marks = [(i, m) for i, m, *_ in stories] + [x for x in MORE if stories is STORIES and x[0] < len(feeds)]
    fs = [{"name": name, "colour": colour, "ok": i not in failed, "error": "not reached" if i in failed else "",
           "marks": [MINUTE - m * 60 for j, m in marks if j == i]} for i, (name, colour) in enumerate(feeds)]
    facts = {"feeds": fs, "stories": rows, "total": len(rows), "read": NOW - 180, "tz": tz, "time_format": time_format}
    return SourceView("news", (), facts, SourceStatus(state=state, last_ok=now - 180), now, "UTC")


def picture(opened: bool = False, w: int = 1920, h: int = 1080):
    from ttywall.render import gfx

    sc = gfx.make_scene("news", w, h, fmt="xrgb8888", source="news")
    sc.set_data(view())
    if opened:
        sc.set_view("s0", True)
    return sc.render(NOW)
