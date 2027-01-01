"""An invented family for the household page (#825): built with the plugin's own snapshot, so the facts are what a
display gets. 11 November 2026 is a Wednesday."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from ttywall.core import boards as B
from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView
from ttywall.plugins._ical import Event
from ttywall.plugins.household import HouseholdPlugin, board_def
from ttywall.render import gfx

UTC = timezone.utc
NOW = datetime(2026, 11, 11, 18, 40, tzinfo=UTC).timestamp()
OPTIONS = {
    "title": "Our week",
    "bins": [{"keyword": "paper", "name": "Blue bin", "colour": "blue", "icon": "paper", "contents": "Paper and card"},
             {"keyword": "garden", "name": "Green bin", "colour": "green", "icon": "garden",
              "contents": "Garden waste"},
             {"keyword": "rubbish", "name": "Grey bin", "colour": "grey", "icon": "general", "contents": "The rest"}],
    "turns": [{"task": "Dishwasher", "people": "Leo, Nora, Sam", "start": "2026-11-11"},
              {"task": "Set the table", "people": "Nora, Sam", "start": "2026-11-11"},
              {"task": "Bins out", "people": "Sam, Leo", "every": "week", "start": "2026-11-09"},
              {"task": "Feed the cat", "people": "Nora, Leo", "start": "2026-11-11"}],
    "people": ["Maya", "Grandma"],
    "privacy": "names",
    "dates": [{"date": "2026-11-23", "name": "Seaside"}],
}
DINNERS = [["wed", "Vegetable lasagne", "Maya", "19:15"], ["thu", "Fish fingers and peas", "Leo", "18:00"]]


def _at(day: int, h: int = 0, m: int = 0, month: int = 11) -> float:
    return datetime(2026, month, day, h, m, tzinfo=UTC).timestamp()


def events(*rows: tuple[int, str, str]) -> list[Event]:
    out = []
    for day, at, title in rows:
        if at:
            h, m = map(int, at.split(":"))
            start = _at(day, h, m)
            out.append(Event(f"u{day}{at}", title, start, start + 3600, False))
        else:
            out.append(Event(f"u{day}", title, _at(day), _at(day) + 86400, True))
    return out


FEEDS = {"bins": events((12, "", "Paper and card collection"), (19, "", "Garden waste"),
                        (26, "", "Rubbish and paper")),
         "events": events((12, "16:30", "Swimming (Nora)"), (13, "19:00", "Film night"),
                          (14, "10:00", "Football, away match, Leo"), (15, "12:30", "Grandma comes for lunch"))}


def engine(options: dict | None = None, *, at: float = NOW, privacy: str = "", rows: list | None = None):
    clock = [at]
    eng = B.BoardEngine(lambda: clock[0])
    eng.configure("home", [board_def("home", OPTIONS if options is None else options)])
    if rows is None:
        rows = DINNERS
    if rows:
        do(eng, "set", rows, "dinner")
    if privacy:
        do(eng, "set", privacy, "privacy")
    return eng, clock


def do(eng: B.BoardEngine, action: str, value=None, field: str | None = None) -> dict:
    return eng.command("home/home", action, field, value, by="test", origin=f"test{len(eng._posts)}")


def view_of(eng: B.BoardEngine, options: dict | None = None, now: float = NOW, *, feeds: dict | None = None,
            failed: dict | None = None, state: SourceState = SourceState.FRESH) -> SourceView:
    d = eng.defs("home")[0]
    snap = HouseholdPlugin().snapshot(eng, d, OPTIONS if options is None else options,
                                      FEEDS if feeds is None else feeds, failed or {}, now)
    return SourceView("home", snap.items, snap.facts, SourceStatus(state=state, last_ok=now - 1), now)


def view(now: float = NOW, *, options: dict | None = None, privacy: str = "", feeds: dict | None = None,
         failed: dict | None = None, state: SourceState = SourceState.FRESH, rows: list | None = None) -> SourceView:
    eng, _ = engine(options, at=now, privacy=privacy, rows=rows)
    return view_of(eng, options, now, feeds=feeds, failed=failed, state=state)


def transit(now: float = NOW, state: SourceState = SourceState.FRESH) -> SourceView:
    t = now + 20 * 60
    items = (Item("departure/1", "17 to Centre", Severity.OK, "",
                  labels={"kind": "departure", "time": str(int(t)), "route": "17", "stop_name": "Mill Lane"}),)
    return SourceView("bus", items, {}, SourceStatus(state=state, last_ok=now - 1), now)


def weather(now: float = NOW, state: SourceState = SourceState.FRESH) -> SourceView:
    day = datetime.fromtimestamp(now, UTC).date()
    rows = [{"date": (day + timedelta(days=k)).isoformat(), "high": 9, "low": 4, "pop": 70, "code": 61}
            for k in range(3)]
    return SourceView("wx", (), {"daily": rows, "temp_unit": "°C"}, SourceStatus(state=state, last_ok=now - 1), now)


def scene(w: int = 1920, h: int = 1080, **kw):
    opts = {"title": "", "hour_format": "24h", "weather": "wx", "transit": "bus", **kw}
    return gfx.make_scene("household", w, h, fmt="xrgb8888", **opts)


def picture(now: float = NOW, w: int = 1920, h: int = 1080, view_kw: dict | None = None, companions: dict | None = None,
            **kw):
    sc = scene(w, h, **kw)
    sc.set_data(view(now, **(view_kw or {})))
    sc.set_companions({"weather": weather(now), "transit": transit(now)} if companions is None else companions)
    return sc.render(now)
