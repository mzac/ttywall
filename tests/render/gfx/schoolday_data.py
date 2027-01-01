"""An invented school for the school day page (#822): built with the plugin's own snapshot, so the facts are what a
display gets. 10 November 2026 is a Tuesday in week B."""
from __future__ import annotations

from datetime import date, datetime, timezone

from ttywall.core import boards as B
from ttywall.core import schoolday as S
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.schoolday import SchoolDayPlugin
from ttywall.render import gfx

NOW = datetime(2026, 11, 10, 11, 33, tzinfo=timezone.utc).timestamp()
TITLE = "Hillside School"
ROWS = [("08:40", "08:55", "Registration"), ("08:55", "09:45", "Period 1"), ("09:45", "10:35", "Period 2"),
        ("10:35", "10:55", "Break"), ("10:55", "11:45", "Period 3"), ("11:45", "12:35", "Period 4"),
        ("12:35", "13:25", "Lunch"), ("13:25", "14:15", "Period 5"), ("14:15", "15:05", "Period 6")]
OPTIONS = {
    "plans": [{"id": "normal", "label": "normal day"}, {"id": "short", "label": "Short day"}],
    "periods": [{"plan": "normal", "start": a, "end": b, "label": n} for a, b, n in ROWS]
    + [{"plan": "short", "start": a, "end": b, "label": n}
       for a, b, n in (("08:40", "09:10", "Registration"), ("09:10", "09:50", "Period 1"),
                       ("09:50", "10:30", "Period 2"), ("10:30", "10:45", "Break"), ("10:45", "11:25", "Period 3"),
                       ("11:25", "12:05", "Period 4"))],
    "week_start": "2026-09-07", "week_names": "A, B",
    "holidays": [{"from": "2026-12-21", "to": "2027-01-03", "name": "Winter holiday"}],
}
NOTICE = {"notice": "Assembly in the hall", "notice_period": "Period 6", "notice_detail": "Years 7 and 8"}


def engine(options: dict | None = None, *, at: float = NOW) -> tuple[B.BoardEngine, list, S.Timetable]:
    clock = [at]
    eng = B.BoardEngine(lambda: clock[0])
    tt = S.build(OPTIONS if options is None else options)
    eng.configure("school", [S.board_def("school", tt, "UTC")])
    return eng, clock, tt


def do(eng: B.BoardEngine, action: str, value=None, field: str | None = "plan") -> dict:
    return eng.command("school/today", action, field, value, by="test", origin=f"test{len(eng._posts)}")


def view_of(eng: B.BoardEngine, tt: S.Timetable, now: float = NOW,
            state: SourceState = SourceState.FRESH) -> SourceView:
    d = eng.defs("school")[0]
    snap = SchoolDayPlugin().snapshot(eng, d, tt, now)
    return SourceView("school", (), snap.facts, SourceStatus(state=state, last_ok=now - 1), now)


def view(now: float = NOW, *, notice: dict | None = None, plan: str = "", options: dict | None = None,
         state: SourceState = SourceState.FRESH) -> SourceView:
    eng, _clock, tt = engine(options, at=now)
    for k, v in (NOTICE if notice is None else notice).items():
        do(eng, "set", v, k)
    if plan:
        do(eng, "set", plan)
    return view_of(eng, tt, now, state)


def at(month: int, day: int, hour: int, minute: int, second: int = 0, year: int = 2026) -> float:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc).timestamp()


def case(name: str):
    """(view, now, alert counts) of one picture."""
    now, alert, kw = NOW, (0, 0, False), {}
    if name == "break":
        now = at(11, 10, 10, 41)
    elif name == "lastfive":
        now = at(11, 10, 11, 40, 48)
    elif name == "before":
        now = at(11, 10, 7, 5)
    elif name == "justbefore":
        now = at(11, 10, 8, 28)
    elif name == "after":
        now = at(11, 10, 16, 30)
    elif name == "weekend":
        now = at(11, 14, 10, 0)
    elif name == "holiday":
        now = at(12, 22, 10, 0)
    elif name == "short":
        now, kw = at(11, 10, 10, 50), {"plan": "Short day", "notice": {}}
    elif name == "stale":
        kw = {"state": SourceState.STALE}
    elif name == "empty":
        kw = {"options": {}, "notice": {}}
    elif name == "crit":
        alert = (1, 0, False)
    elif name == "long":
        rows = [{"start": f"{8 + i // 2:02d}:{30 * (i % 2):02d}", "end": f"{8 + i // 2:02d}:{30 * (i % 2) + 29:02d}",
                 "label": f"Independent study group {i + 1}"} for i in range(20)]
        kw = {"options": {"periods": rows, "week_start": "2026-09-07"},
              "notice": {"notice": "The sports hall and the library are closed all afternoon",
                         "notice_period": "Independent study group 12", "notice_detail": "Use the north door"}}
    return view(now, **kw), now, alert


def picture(name: str = "", w: int = 1920, h: int = 1080, hour_format: str = "24h"):
    v, now, alert = case(name)
    sc = gfx.make_scene("schoolday", w, h, fmt="xrgb8888", source="school", title=TITLE, hour_format=hour_format)
    sc.set_alert(*alert)
    sc.set_data(v)
    return sc.render(now)
