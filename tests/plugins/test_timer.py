"""timer source: snapshot, items, widgets (goldens), schema, run loop, no secrets/IO."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.harness import Harness, T0, check_golden, view_of
from ttywall.core import timers as T
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins import timer as P
from ttywall.plugins.base import load_registry, validate_options

TIMERS = [
    {"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m", "finish_item": "warn"},
    {"id": "pasta", "label": "Pasta", "kind": "timer", "duration": "12m", "role": "ok"},
    {"id": "launch", "label": "Maintenance window ends", "kind": "countdown", "target": "2027-01-15 08:00",
     "start": "2027-01-15 06:00", "role": "warn"},
    {"id": "watch", "label": "Stopwatch", "kind": "stopwatch"},
]


@pytest.fixture
def eng():
    e = T.TimerEngine(lambda: e_clock[0])
    e_clock = [T0]
    e.t = e_clock
    T.install(e)
    e.configure("t1", T.parse_defs("t1", {"timers": TIMERS}))
    yield e
    T.install(None)
    P.set_store(None)


def snap(e):
    return P.build_snapshot("t1", e, e.t[0])


def test_registered_and_schema():
    assert "timer" in load_registry().names()
    validate_options(P.TimerPlugin, {"id": "t1", "type": "timer", "timers": TIMERS})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(P.TimerPlugin, {"id": "t1", "type": "timer", "timers": [{"id": "x", "bogus": 1}]})
    for bad in ({"id": "a", "kind": "timer"}, {"id": "a", "kind": "countdown", "target": "soon"},
                {"id": "a", "kind": "timer", "duration": "5m", "role": "pink"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(P.TimerPlugin, {"id": "t1", "type": "timer", "timers": [bad]})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(P.TimerPlugin, {"id": "t1", "type": "timer", "timers": [TIMERS[0], TIMERS[0]]})


def test_snapshot_items_and_ticking(eng):
    eng.t[0] = T0 - 7000
    eng.tick()
    s = snap(eng)
    assert s.facts["count"] == 4 and s.facts["running"] == 1 and s.facts["tick"] != 0   # the countdown runs
    assert list(s.items) == []
    eng.command("t1/tea", "start")
    eng.t[0] += 301
    eng.tick()
    s = snap(eng)
    assert [(i.key, i.severity.label) for i in s.items] == [("tea/finished", "warn")]
    assert s.facts["finished"] == 1


def test_idle_source_does_not_tick():
    e = T.TimerEngine(lambda: T0)
    e.configure("t1", T.parse_defs("t1", {"timers": [TIMERS[0]]}))
    assert P.build_snapshot("t1", e).facts["tick"] == 0


def test_ha_rows_shown_with_from(eng):
    class Store:
        def source_ids(self):
            return ["ha"]

        def fact(self, sid, key, default=None):
            return [{"id": "timer.oven", "key": "timer.oven", "label": "Oven", "kind": "timer", "state": "running",
                     "end": T0 + 600, "duration": 1200, "role": "accent", "seconds": True, "ha": True}] \
                if (sid, key) == ("ha", "timers") else default

    P.set_store(Store())
    assert P.build_snapshot("t1", eng, T0).facts["tick"] != 0
    v = view_of(snap(eng), T0)
    rows = P.rows_for(v, {"from": ["ha"], "own": False})
    assert [r["label"] for r in rows] == ["Oven"] and rows[0]["_v"]["digits"] == "10:00"
    assert len(P.rows_for(v, {"from": ["ha"]})) == 5
    assert [r["id"] for r in P.rows_for(v, {"timers": ["tea"]})] == ["tea"]


def make_view(eng, **commands):
    eng.t[0] = datetime(2027, 1, 15, 6, 30, tzinfo=timezone.utc).timestamp()
    eng.tick()
    eng.command("t1/tea", "start")
    eng.command("t1/pasta", "start")
    eng.command("t1/pasta", "pause")
    eng.command("t1/watch", "start")
    eng.t[0] += 125
    return view_of(snap(eng), eng.t[0])


@pytest.mark.parametrize("name,widget", [("big", P.BigWidget), ("list", P.ListWidget), ("tile", P.TileWidget)])
def test_widget_goldens(eng, name, widget):
    v = make_view(eng)
    check_golden(f"timer_{name}", widget({}), v)


def test_big_finished_and_empty(eng):
    v = make_view(eng)
    eng.t[0] += 400
    eng.tick()
    v2 = view_of(snap(eng), eng.t[0])
    check_golden("timer_big_finished", P.BigWidget({"timers": ["tea"], "label": "Tea is ready"}), v2)
    check_golden("timer_list_empty", P.ListWidget({"timers": ["nope"]}), v2)


def test_widget_options_schema_is_valid():
    for w in (P.BigWidget, P.ListWidget, P.TileWidget):
        jsonschema.Draft202012Validator.check_schema(w.options_schema)


async def test_run_loop_publishes_and_wakes():
    e = T.TimerEngine()
    T.install(e)
    h = Harness(P.TimerPlugin(), {"timers": [TIMERS[0]]}, interval=60)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert h.last.facts["running"] == 0
        n = len(h.snaps)
        e.command("t1/tea", "start")                       # a command wakes the loop at once (no 1 s wait)
        await h.until(lambda: len(h.snaps) > n, timeout=0.5)
        assert h.last.facts["running"] == 1 and h.last.facts["tick"] != 0
    finally:
        await h.stop()
        T.install(None)
    assert e.sources() == []                                # forgotten when the source stops


def test_homeassistant_timer_rows():
    from ttywall.plugins.homeassistant import HomeAssistantPlugin, _State, _hms, _iso_epoch

    assert _hms("0:05:00") == 300 and _hms("1:00:30.5") == 3630 and _hms("x") is None
    assert _iso_epoch("2027-01-15T08:00:00+00:00") == T0 and _iso_epoch("2027-01-15 08:00:00") is None
    p = HomeAssistantPlugin(now=lambda: T0)

    def st(state, **attrs):
        s = _State()
        s.state, s.attrs = state, attrs
        return s

    p._states = {
        "timer.oven": st("active", friendly_name="Oven", duration="0:20:00", finishes_at="2027-01-15T08:10:00+00:00"),
        "timer.tea": st("paused", duration="0:05:00", remaining="0:02:30"),
        "timer.idle": st("idle", duration="0:01:00"),
        "sensor.wash_end": st("2027-01-15T09:00:00+00:00", device_class="timestamp", friendly_name="Washer done"),
        "input_datetime.launch": st("2027-01-16 08:00:00", has_date=True, has_time=True, timestamp=T0 + 86400),
        "input_datetime.timeonly": st("08:00:00", has_date=False, has_time=True),
        "sensor.temp": st("21", device_class="temperature"),
        "timer.hidden": st("active", duration="0:20:00", finishes_at="2027-01-15T08:10:00+00:00"),
    }
    rows = {r["id"]: r for r in p._timer_rows(frozenset(p._states) - {"timer.hidden"})}
    assert set(rows) == {"timer.oven", "timer.tea", "timer.idle", "sensor.wash_end", "input_datetime.launch"}
    assert rows["timer.oven"]["end"] == T0 + 600 and rows["timer.oven"]["label"] == "Oven"
    assert rows["timer.tea"]["remaining"] == 150 and rows["timer.tea"]["state"] == "paused"
    assert rows["sensor.wash_end"]["kind"] == "countdown" and rows["sensor.wash_end"]["end"] == T0 + 3600
    v = T.describe(rows["timer.oven"], T0 + 700)           # ran out between two publishes: shown as finished
    assert v["state"] == "finished" and v["digits"] == "00:00"
    assert T.describe(rows["timer.tea"], T0)["digits"] == "02:30"


def test_big_countdown_days_away(eng):
    """A countdown more than a day away: the big digits are the days, the time of day goes on the line under them."""
    eng.configure("t1", T.parse_defs("t1", {"timers": TIMERS + [
        {"id": "trip", "label": "Holiday", "kind": "countdown", "target": "2027-02-07 18:30", "start": "2027-01-01 00:00"}]}))
    v = view_of(snap(eng), eng.t[0])
    r = P.rows_for(v, {"timers": ["trip"]})[0]
    assert r["_v"]["digits"] == "23" and r["_v"]["text"] == "23d 10:30:00" and r["_v"]["days"] == "days 10:30:00"
    check_golden("timer_big_days", P.BigWidget({"timers": ["trip"]}), v)
