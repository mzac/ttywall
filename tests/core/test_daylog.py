"""The record of "The day as a picture" (#827): five-minute means of fresh values, what is kept and for how long,
the runtime state, a rename, and the incidents of a day."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from ttywall.core import daylog as DL
from ttywall.core.state import Snapshot, SourceState, Store
from ttywall.core.timeline import CRIT, Timeline

UTC = timezone.utc
T0 = datetime(2026, 12, 22, 14, 0, tzinfo=UTC).timestamp()
PAGE = {"graphics": {"scene": "daypicture", "source": "wx", "inputs": {"solar": "roof.pv_w"}}}
KEY = "wx|UTC|solar=roof.pv_w"


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def store(clock: Clock, path: str | None = None, page: dict = PAGE) -> Store:
    st = Store(path=path, clock=clock)
    st.pages = {"day": page}
    st.register_source("wx", interval=600)
    st.register_source("roof", interval=600)
    return st


def publish(st: Store, temp: float, unit: str = "°C", pv: float = 2000.0) -> None:
    st.publish("wx", Snapshot(items=[], facts={"temperature": temp, "temp_unit": unit, "wind": 10, "wind_unit": "mph",
                                               "precipitation": 0.5, "rain_unit": "mm"}))
    st.publish("roof", Snapshot(items=[], facts={"pv_w": pv}))


def today(st: Store, clock: Clock) -> DL.DayData:
    return st.daylog.record(KEY, "UTC", st.timeline, clock.t)[0]


def test_a_slot_is_the_mean_and_only_finished_slots_are_shown():
    c = Clock(T0)
    st = store(c)
    publish(st, 50.0, "°F")
    st.tick()
    publish(st, 68.0, "°F")
    c.t += 60
    st.tick()
    assert today(st, c).upto == 168 and not any(today(st, c).ran)
    c.t = T0 + 300
    st.tick()
    d = today(st, c)
    assert d.upto == 169 and d.of("temperature")[168] == 15.0        # 10 and 20 °C
    assert d.of("wind")[168] == 16.1 and d.of("rain")[168] == 2.0 and d.of("solar")[168] == 2.0
    assert d.of("load")[168] is None and d.units == ("°F", "mph") and d.ran[168] and not d.ran[167]


def test_a_source_that_is_not_fresh_leaves_a_hole():
    c = Clock(T0)
    st = store(c)
    publish(st, 5.0)
    st.set_source_status("wx", SourceState.FAILED, last_error="boom")
    assert st.view("wx").status.state is not SourceState.FRESH
    st.tick()
    c.t += 300
    st.tick()
    d = today(st, c)
    assert d.ran[168] and d.of("temperature")[168] is None and d.of("solar")[168] == 2.0


def test_kept_for_keep_days_in_the_runtime_state_and_small(tmp_path):
    path = str(tmp_path / "state.json")
    page = {"graphics": {**PAGE["graphics"], "keep_days": 2}}
    c = Clock(T0)
    st = store(c, path, page)
    for n in range(5):
        c.t = T0 + n * 86400
        publish(st, 1.0 + n)
        st.tick()
        c.t += 300
        st.tick()
    assert sorted(st.daylog.logs[KEY]) == ["2026-12-24", "2026-12-25", "2026-12-26"]
    again = store(c, path, page)
    assert again.daylog.logs[KEY]["2026-12-25"].values["temperature"][168] == 40
    # a full week of noisy values stays far below the 64 KiB of a plugin's state
    import random

    rng = random.Random(1)
    for k in range(8):
        day = DL.Day()
        for values in day.values.values():
            values[:] = values.__class__("h", (rng.randint(-300, 600) for _ in range(DL.SLOTS)))
        st.daylog.logs[KEY][f"2027-01-0{k + 1}"] = day
    assert len(json.dumps(st.daylog.to_doc()[KEY])) < 64 * 1024


def test_a_broken_entry_is_dropped():
    log = DL.DayLog()
    log.load({KEY: {"2026-12-22": {"d": "!!"}, "nonsense": {}, "2026-12-21": DL.Day().pack()}, "x": 3})
    assert list(log.logs) == [KEY] and list(log.logs[KEY]) == ["2026-12-21"]
    log.load(None)


def test_messages_mark_their_slot_without_their_text():
    c = Clock(T0)
    st = store(c)
    st.tick()
    st.messages.post("dinner is ready")
    c.t += 10
    st.tick()
    c.t = T0 + 300
    st.tick()
    assert today(st, c).messages == (168,)
    assert "dinner" not in json.dumps(st.daylog.to_doc())


def test_rename_moves_the_record():
    c = Clock(T0)
    st = store(c)
    publish(st, 5.0)
    st.tick()
    st.daylog.rename("roof", "pv")
    assert list(st.daylog.logs) == ["wx|UTC|solar=pv.pv_w"]
    st.daylog.rename("wx", "outside")
    assert list(st.daylog.logs) == ["outside|UTC|solar=pv.pv_w"]


def test_incidents_of_a_day_come_from_the_timeline():
    tl = Timeline()
    at = datetime(2026, 12, 21, 23, 50, tzinfo=UTC).timestamp()
    tl.observe("node1", CRIT, at)
    tl.observe("node1", 0, at + 3600)
    tl.observe("blip", CRIT, T0)
    tl.observe("blip", 0, T0 + 5)
    got = DL.incidents(tl, date(2026, 12, 22), ZoneInfo("UTC"), T0 + 60)
    assert [(a, b, level, sid) for a, b, level, sid, _x, _y in got] == [(0, 9, "crit", "node1")]
    assert DL.incidents(tl, date(2026, 12, 21), ZoneInfo("UTC"), T0)[0][:2] == (286, 287)


def test_an_open_incident_grows_with_the_strokes_only():
    tl = Timeline()
    tl.observe("node1", CRIT, T0)
    tz, day = ZoneInfo("UTC"), date(2026, 12, 22)
    a, b, c = (DL.incidents(tl, day, tz, T0 + s) for s in (610, 700, 900))
    assert a == b != c and (a[0][:2], c[0][:2]) == ((168, 169), (168, 170))


def test_clock_change_days():
    berlin = ZoneInfo("Europe/Berlin")
    assert DL.skipped_slots(date(2026, 3, 29), berlin) == frozenset(range(24, 36))
    assert DL.skipped_slots(date(2026, 10, 25), berlin) == frozenset()
    a, b = DL.bounds(date(2026, 10, 25), berlin)
    assert b - a == 25 * 3600
