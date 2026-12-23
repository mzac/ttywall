"""Timer engine (core/timers.py): time travel with a fake clock."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from ttywall.core.timers import (TimerEngine, TimerError, clock_text, countdown_window, day_rest, describe, make_def,
                                 parse_defs, parse_seconds)


class Clk:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def eng(clk=None, state=None, saved=None):
    clk = clk or Clk()
    e = TimerEngine(clk, state=state, save=(saved.append if saved is not None else None), default_tz="UTC")
    return e, clk


def defs(*raw, source="t"):
    return parse_defs(source, {"timers": list(raw)})


def test_parse_seconds():
    assert parse_seconds("25m") == 1500 and parse_seconds("1h30m") == 5400 and parse_seconds("1:30:00") == 5400
    assert parse_seconds("05:00") == 300 and parse_seconds(90) == 90 and parse_seconds("2d") == 172800
    for bad in ("", "abc", -1, True, "1x"):
        with pytest.raises(ValueError):
            parse_seconds(bad)


def test_clock_text():
    assert clock_text(300) == ("05:00", "05:00")
    assert clock_text(3725) == ("1:02:05", "1:02:05")
    assert clock_text(90000 + 61) == ("1", "1d 01:01:01")     # from a day: the digits are the days alone
    assert clock_text(23 * 86400 + 4 * 3600 + 600, seconds=False) == ("23", "23d 04:10")
    assert day_rest("1d 01:01:01") == "day 01:01:01" and day_rest("23d 04:10") == "days 04:10"
    assert day_rest("05:00") == "" and describe({"kind": "timer", "state": "idle", "duration": 3 * 86400}, 0)["days"] == "days 00:00:00"
    assert clock_text(0.2)[0] == "00:01"      # rounded up: 0:00 only when finished
    assert clock_text(3725, seconds=False)[0] == "1:03"


def test_timer_start_pause_resume_finish():
    e, clk = eng()
    e.configure("t", defs({"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m"}))
    d = e.get("t/tea")
    assert e.row(d)["state"] == "idle" and describe(e.row(d), clk.t)["digits"] == "05:00"
    r = e.command("t/tea", "start", by="x")
    assert r["state"] == "running" and r["end"] == clk.t + 300
    clk.t += 100
    r = e.command("t/tea", "pause")
    assert r["state"] == "paused" and r["remaining"] == 200
    clk.t += 1000                                  # paused time does not count
    assert describe(e.row(d), clk.t)["value"] == 200
    r = e.command("t/tea", "resume")
    assert r["end"] == clk.t + 200
    r = e.command("t/tea", "add", 60)
    assert r["end"] == clk.t + 260
    clk.t += 259
    assert e.tick() == []
    clk.t += 2
    ev = e.tick()
    assert len(ev) == 1 and ev[0].key == "t/tea" and e.row(d)["state"] == "finished"
    assert e.tick() == []                          # once
    e.command("t/tea", "cancel")
    assert e.row(d)["state"] == "idle"
    r = e.command("t/tea", "start", "10m")         # start for N
    assert r["end"] == clk.t + 600


def test_bad_commands():
    e, _ = eng()
    e.configure("t", defs({"id": "a", "kind": "timer", "duration": 60}, {"id": "w", "kind": "stopwatch"},
                          {"id": "c", "kind": "countdown", "target": "2030-01-01 00:00"}))
    for key, act, code in (("t/a", "pause", "bad_state"), ("t/a", "resume", "bad_state"), ("t/a", "add", "bad_value"),
                           ("t/c", "start", "bad_action"), ("t/w", "add", "bad_action"), ("t/zz", "start", "unknown_timer"),
                           ("t/a", "explode", "bad_action")):
        with pytest.raises(TimerError) as x:
            e.command(key, act, None)
        assert x.value.code == code


def test_stopwatch():
    e, clk = eng()
    e.configure("t", defs({"id": "w", "kind": "stopwatch"}))
    d = e.get("t/w")
    e.command("t/w", "start")
    clk.t += 65
    assert describe(e.row(d), clk.t)["digits"] == "01:05"
    e.command("t/w", "pause")
    clk.t += 500
    assert describe(e.row(d), clk.t)["value"] == 65
    e.command("t/w", "resume")
    clk.t += 5
    assert describe(e.row(d), clk.t)["value"] == 70
    e.command("t/w", "cancel")
    assert describe(e.row(d), clk.t)["value"] == 0


def test_restart_keeps_end_time():
    saved = []
    e, clk = eng(saved=saved)
    e.configure("t", defs({"id": "tea", "kind": "timer", "duration": "5m"}))
    e.command("t/tea", "start")
    snap = saved[-1]
    clk.t += 120
    e2, _ = eng(clk, state=snap)                   # a new process with the same clock
    e2.configure("t", defs({"id": "tea", "kind": "timer", "duration": "5m"}))
    assert describe(e2.row(e2.get("t/tea")), clk.t)["value"] == 180
    clk.t += 200                                   # finished while the server was down: fires at the next tick
    assert [x.key for x in e2.tick()] == ["t/tea"]


def test_oneoff_countdown_progress_and_event():
    e, clk = eng()
    now = datetime.fromtimestamp(clk.t, ZoneInfo("UTC"))
    e.configure("t", defs({"id": "launch", "kind": "countdown", "target": "2027-01-15 08:00",
                           "start": "2027-01-15 06:00"}))
    d = e.get("t/launch")
    start = datetime(2027, 1, 15, 6, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    clk.t = start + 3600
    e.tick()
    v = describe(e.row(d), clk.t)
    assert v["state"] == "running" and v["progress"] == pytest.approx(0.5) and v["digits"] == "1:00:00"
    clk.t = start + 7200 + 1
    assert len(e.tick()) == 1 and e.row(d)["state"] == "finished"
    clk.t += 86400 * 3
    assert e.tick() == [] and e.row(d)["state"] == "finished"


def test_daily_across_dst():
    tz = ZoneInfo("Europe/Berlin")
    d = make_def("t", {"id": "d", "kind": "countdown", "target": "09:00", "repeat": "daily",
                       "timezone": "Europe/Berlin"})
    before = datetime(2027, 3, 27, 10, 0, tzinfo=tz).timestamp()          # the day before the change
    w = countdown_window(d, before)
    assert datetime.fromtimestamp(w.end, tz).strftime("%Y-%m-%d %H:%M") == "2027-03-28 09:00"
    assert datetime.fromtimestamp(w.prev, tz).strftime("%Y-%m-%d %H:%M") == "2027-03-27 09:00"
    assert w.end - w.prev == 23 * 3600                                    # spring forward: a 23 hour day
    w2 = countdown_window(d, w.end + 1)
    assert datetime.fromtimestamp(w2.end, tz).strftime("%H:%M") == "09:00"


def test_weekly_and_series_start():
    tz = ZoneInfo("UTC")
    d = make_def("t", {"id": "w", "kind": "countdown", "target": "mon 18:00", "repeat": "weekly"})
    t = datetime(2027, 6, 2, 12, 0, tzinfo=tz).timestamp()                # a Wednesday
    w = countdown_window(d, t)
    assert datetime.fromtimestamp(w.end, tz).strftime("%a %d %H:%M") == "Mon 07 18:00"
    assert datetime.fromtimestamp(w.prev, tz).strftime("%a %d %H:%M") == "Mon 31 18:00"
    d2 = make_def("t", {"id": "w", "kind": "countdown", "target": "2027-06-10 08:00", "repeat": "daily"})
    w = countdown_window(d2, t)
    assert w.prev is None and datetime.fromtimestamp(w.end, tz).day == 10



def test_daily_on_some_weekdays():
    tz = ZoneInfo("UTC")
    d = make_def("t", {"id": "s", "kind": "countdown", "target": "09:30", "repeat": "daily",
                       "days": "mon,tue,wed,thu,fri"})
    assert d.days == ("mon", "tue", "wed", "thu", "fri")
    fri = datetime(2027, 6, 4, 10, 0, tzinfo=tz).timestamp()             # a Friday, after the moment
    w = countdown_window(d, fri)
    assert datetime.fromtimestamp(w.prev, tz).strftime("%a %H:%M") == "Fri 09:30"
    assert datetime.fromtimestamp(w.end, tz).strftime("%a %d %H:%M") == "Mon 07 09:30"
    sun = datetime(2027, 6, 6, 9, 30, tzinfo=tz).timestamp()
    assert countdown_window(d, sun) == w
    mon = countdown_window(d, w.end)                                      # on the moment: the next one
    assert mon.prev == w.end and datetime.fromtimestamp(mon.end, tz).strftime("%a %d") == "Tue 08"
    later = make_def("t", {"id": "s", "kind": "countdown", "target": "2027-07-01 09:30", "repeat": "daily",
                           "days": "sat"})
    w = countdown_window(later, fri)
    assert w.prev is None and datetime.fromtimestamp(w.end, tz).strftime("%a %m-%d") == "Sat 07-03"
    for bad in ({"days": "monday"}, {"days": ["mon"]}, {"days": "mon", "repeat": "weekly", "target": "mon 09:30"}):
        with pytest.raises(ValueError, match="days"):
            make_def("t", {"id": "s", "kind": "countdown", "target": "09:30", "repeat": "daily", **bad})

def test_repeat_fires_and_shows_finished_briefly():
    e, clk = eng()
    clk.t = datetime(2027, 6, 2, 17, 59, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    e.configure("t", defs({"id": "d", "kind": "countdown", "target": "18:00", "repeat": "daily"}))
    assert e.tick() == []
    clk.t += 61
    ev = e.tick()
    assert len(ev) == 1
    assert e.row(e.get("t/d"))["state"] == "finished"
    clk.t += 40
    assert e.row(e.get("t/d"))["state"] == "running" and e.tick() == []


def test_items_finish_and_last_minutes():
    e, clk = eng()
    e.configure("t", defs({"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m", "finish_item": "warn",
                           "finish_hold": 2, "last_minutes": 1, "last_severity": "warn"},
                          {"id": "off", "kind": "timer", "duration": 10}))
    assert e.items("t") == []
    e.command("t/tea", "start")
    e.command("t/off", "start")
    clk.t += 200
    assert e.items("t") == []
    clk.t += 60
    it = e.items("t")
    assert [(i[0], i[1]) for i in it] == [("tea/ending", "warn")]
    clk.t += 60
    e.tick()
    assert [(i[0], i[1]) for i in e.items("t")] == [("tea/finished", "warn")]
    clk.t += 121
    assert e.items("t") == []                       # held for 2 minutes only (the "off" timer never raises one)


def test_repeating_countdown_item_holds_finish_hold_minutes():
    """The display shows "finished" for half a minute; the item stays the finish_hold minutes (0 = 10)."""
    e, clk = eng()
    clk.t = datetime(2027, 6, 2, 17, 59, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    e.configure("t", defs({"id": "d", "label": "Stand-up", "kind": "countdown", "target": "18:00", "repeat": "daily",
                           "finish_item": "warn", "finish_hold": 3},
                          {"id": "z", "kind": "countdown", "target": "18:00", "repeat": "daily", "finish_item": "info",
                           "finish_hold": 0}))
    e.tick()
    assert e.items("t") == []
    clk.t += 120                                   # 18:01, the row counts to tomorrow again
    assert e.row(e.get("t/d"))["state"] == "running"
    assert sorted((i[0], i[1]) for i in e.items("t")) == [("d/finished", "warn"), ("z/finished", "info")]
    clk.t += 150                                   # 18:03:30
    assert [i[0] for i in e.items("t")] == ["z/finished"]
    clk.t += 7 * 60                                # 18:10:30
    assert e.items("t") == []


def test_quick_timers():
    saved = []
    e, clk = eng(saved=saved)
    with pytest.raises(TimerError):
        e.quick("x", 60)
    e.configure("b", defs({"id": "a", "kind": "timer", "duration": 5}, source="b"))
    e.configure("a", [])
    r = e.quick("Pasta", "10m")
    assert r["key"] == "a/q1" and r["state"] == "running" and r["label"] == "Pasta"
    assert [x.key for x in e.defs("a")] == ["a/q1"]
    clk.t += 601
    e.tick()
    assert e.row(e.get("a/q1"))["state"] == "finished"
    clk.t += 601
    e.tick()
    with pytest.raises(TimerError):
        e.get("a/q1")
    r = e.quick("Again", 60)
    e.command(r["key"], "cancel")
    with pytest.raises(TimerError):
        e.get(r["key"])


def test_label_override_and_invalid_defs():
    e, _ = eng()
    e.configure("t", defs({"id": "a", "label": "Tea", "kind": "timer", "duration": 5}, {"id": "bad id"},
                          {"id": "a", "kind": "timer", "duration": 9}, {"id": "n", "kind": "timer"}))
    assert [d.id for d in e.defs("t")] == ["a"]
    e.command("t/a", "label", "Coffee")
    assert e.row(e.get("t/a"))["label"] == "Coffee"
    e.command("t/a", "label", "")
    assert e.row(e.get("t/a"))["label"] == "Tea"
