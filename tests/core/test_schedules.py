"""M11 acceptance: schedules and who wins (docs/architecture.md 17.5)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import FakeClock
from ttywall.config import ConfigError, build_config
from ttywall.control.controller import StoreController, command_source
from ttywall.core.schedules import ScheduleEngine
from ttywall.core.state import Store

TZ = ZoneInfo("Europe/Berlin")


def at(day: int, hh: int, mm: int = 0) -> float:
    """Local time in the server's zone on 2026-03-<day>."""
    return datetime(2026, 3, day, hh, mm, tzinfo=TZ).timestamp()


def config(schedules: dict | None = None, **extra):
    data = {
        "general": {"timezone": "Europe/Berlin"},
        "pages": {"a": {"boxes": []}, "b": {"boxes": []}},
        "dashboards": {"day": {"pages": ["a"]}, "night": {"pages": ["b"]}},
        "displays": {"d1": {}, "d2": {}},
        "schedules": schedules if schedules is not None else {"night": {"start": "23:00", "end": "07:00", "set": {"screen": "off"}}},
        **extra,
    }
    return build_config(data)


class Rig:
    def __init__(self, cfg, store=None, t0=at(10, 12)):
        self.clock = FakeClock(t0)
        self.store = store or Store(clock=self.clock)
        self.ctl = StoreController(self.store, None)
        self.cfg = cfg
        self.engine = ScheduleEngine(self.store, self.ctl, lambda: self.cfg, self.clock)

    def tick(self, t: float) -> list[str]:
        self.clock.t = t
        return self.engine.evaluate(t)

    def screen(self, d="d1"):
        return self.store.display_state(d).get("screen", True)


def test_off_at_23_on_at_07():
    r = Rig(config())
    r.tick(at(10, 22, 59))
    assert r.screen() is True
    r.tick(at(10, 23, 0))
    assert r.screen() is False and r.screen("d2") is False
    r.tick(at(11, 3))
    assert r.screen() is False
    r.tick(at(11, 7, 0))
    assert r.screen() is True
    assert r.store.display_prov("d1")["screen"]["by"] == "schedule night ended"


def test_a_home_assistant_on_at_2330_stays_on_until_07():
    r = Rig(config())
    r.tick(at(10, 23, 0))
    r.clock.t = at(10, 23, 30)
    with command_source("MQTT command"):
        r.ctl.set_screen("d1", True)  # someone walked in
    for t in (at(10, 23, 31), at(11, 1), at(11, 6, 59)):
        r.tick(t)
        assert r.screen("d1") is True, "the schedule must not re-assert itself"
    assert r.screen("d2") is False  # only d1 had a command
    r.tick(at(11, 7, 0))
    assert r.screen("d1") is True and r.screen("d2") is True


def test_restart_at_0200_with_no_command_since_2300_is_dark():
    cfg = config()
    r = Rig(cfg)
    r.tick(at(10, 22, 0))
    # the server was down from 22:00 to 02:00 and the runtime state was lost: only the schedule is known
    fresh = Rig(cfg, t0=at(11, 2))
    assert fresh.screen() is True
    fresh.tick(at(11, 2, 0))
    assert fresh.screen() is False
    assert fresh.store.display_prov("d1")["screen"]["at"] == at(10, 23, 0)  # stamped with the boundary, not "now"


def test_restart_keeps_a_command_that_is_newer_than_the_boundary(tmp_path):
    """The restart rule: the last boundary and the last command are both kept in the runtime state; the later one decides."""
    cfg = config()
    path = tmp_path / "state.json"
    clock = FakeClock(at(10, 12))
    s1 = Store(path=path, clock=clock)
    r1 = Rig(cfg, s1)
    r1.clock = clock
    r1.engine = ScheduleEngine(s1, r1.ctl, lambda: cfg, clock)
    r1.tick(at(10, 23, 0))
    clock.t = at(10, 23, 30)
    s1.set_display_state("d1", screen=True, by="MQTT command")
    s1.save()
    # restart at 02:00: a new Store reads the same state
    s2 = Store(path=path, clock=FakeClock(at(11, 2)))
    r2 = Rig(cfg, s2, t0=at(11, 2))
    r2.engine.evaluate(at(11, 2))
    assert s2.display_state("d1")["screen"] is True  # the 23:30 command is later than the 23:00 boundary
    assert s2.display_state("d2")["screen"] is False  # d2 never had one: dark after the reconnect
    assert s2.display_prov("d1")["screen"]["by"] == "MQTT command"


def test_two_schedules_overlap_the_later_start_holds_then_the_other_resumes():
    cfg = config({"all-night": {"start": "21:00", "end": "07:00", "set": {"screen": "off", "theme": "amber"}},
                  "guests": {"start": "23:00", "end": "23:30", "set": {"screen": "on"}}})
    r = Rig(cfg)
    r.tick(at(10, 21, 0))
    assert r.screen() is False
    r.tick(at(10, 23, 0))
    assert r.screen() is True  # started later: holds
    r.tick(at(10, 23, 30))
    assert r.screen() is False  # guests ended: the other's values apply for the rest of its window
    assert r.store.display_state("d1")["theme"] == "amber"
    r.tick(at(11, 7, 0))
    assert r.screen() is True and "theme" not in r.store.display_state("d1")  # baseline: assigned theme


def test_schedule_sets_dashboard_page_theme_rotate_flash_and_returns_to_baseline():
    cfg = config({"nights": {"start": "22:00", "end": "06:00", "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                             "displays": ["d1"],
                             "set": {"dashboard": "night", "page": "b", "theme": "amber", "rotate": False, "flash": False}}})
    r = Rig(cfg)
    r.tick(at(10, 22, 0))
    st = r.store.display_state("d1")
    assert st["dashboard"] == "night" and st["page"] == "b" and st["theme"] == "amber"
    assert st["rotate"] is False and st["flash"] is False
    assert r.store.display_state("d2") == {}  # not in the schedule's displays
    r.tick(at(11, 6, 0))
    st = r.store.display_state("d1")
    assert "dashboard" not in st and "theme" not in st and "rotate" not in st and "flash" not in st


def test_days_and_midnight_crossing_belong_to_the_start_day():
    cfg = config({"weekend": {"start": "23:00", "end": "07:00", "days": ["sat"], "set": {"screen": "off"}}})
    r = Rig(cfg, t0=at(13, 12))  # 2026-03-13 is a Friday
    r.tick(at(13, 23, 30))
    assert r.screen() is True  # a Friday night is not in "sat"
    r.tick(at(14, 23, 30))  # Saturday 23:30
    assert r.screen() is False
    r.tick(at(15, 3))  # Sunday morning: the window that started on Saturday is still open
    assert r.screen() is False
    r.tick(at(15, 7, 0))
    assert r.screen() is True


def test_schedules_switch_off_means_only_commands_count():
    r = Rig(config())
    r.ctl.set_schedules("d1", False)
    r.tick(at(10, 23, 30))
    assert r.screen("d1") is True and r.screen("d2") is False
    r.ctl.set_schedules("d1", True)
    r.tick(at(10, 23, 31))
    assert r.screen("d1") is False  # switched on again: the last boundary is later than the last command


def test_explain_says_who_and_when():
    r = Rig(config())
    r.tick(at(10, 23, 0))
    r.clock.t = at(10, 23, 31)
    with command_source("MQTT command"):
        r.ctl.set_screen("d2", True)
    doc = r.engine.explain("d2", at(10, 23, 40))
    assert doc["properties"]["screen"] == {"value": True, "set_by": "MQTT command", "at": at(10, 23, 31)}
    assert doc["active"] == ["night"]
    assert [(e["kind"], e["schedule"]) for e in doc["today"]] == [("end", "night"), ("start", "night")]
    assert r.engine.explain("d1", at(10, 23, 40))["properties"]["screen"]["set_by"] == "schedule night"


def test_bad_schedules_are_refused():
    with pytest.raises(ConfigError, match="start"):
        config({"x": {"start": "25:00", "end": "07:00", "set": {"screen": "off"}}})
    with pytest.raises(ConfigError, match="unknown dashboard"):
        config({"x": {"start": "01:00", "end": "02:00", "set": {"dashboard": "nope"}}})
    with pytest.raises(ConfigError, match="unknown theme"):
        config({"x": {"start": "01:00", "end": "02:00", "set": {"theme": "nope"}}})
    with pytest.raises(ConfigError):
        config({"x": {"start": "01:00", "end": "02:00", "set": {}}})


def test_server_down_across_the_start_with_an_older_command_is_dark_and_a_critical_wake_stays_on(tmp_path):
    """17.5 table: a command at 22:00 (before the window), the server down from 22:30 to 02:00: the 23:00 start is
    the later of the two and decides. Then a "critical wakes the screen" automation at 03:00 is a command: it
    stays on, also across the 07:00 end (a no-op) and another restart."""
    cfg = config()
    path = tmp_path / "state.json"
    clock = FakeClock(at(10, 22))
    s1 = Store(path=path, clock=clock)
    with command_source("MQTT command"):
        StoreController(s1, None).set_screen("d1", True)
    s1.save()
    clock2 = FakeClock(at(11, 2))
    s2 = Store(path=path, clock=clock2)
    e2 = ScheduleEngine(s2, StoreController(s2, None), lambda: cfg, clock2)
    e2.evaluate(at(11, 2))
    assert s2.display_state("d1")["screen"] is False
    clock2.t = at(11, 3)
    with command_source("MQTT command"):
        StoreController(s2, None).set_screen("d1", True)
    for t in (at(11, 3, 1), at(11, 6, 59)):
        e2.evaluate(t)
        assert s2.display_state("d1")["screen"] is True
    s2.save()
    s3 = Store(path=path, clock=FakeClock(at(11, 4)))
    ScheduleEngine(s3, StoreController(s3, None), lambda: cfg, s3.clock).evaluate(at(11, 4))
    assert s3.display_state("d1")["screen"] is True
    assert s3.display_state("d2")["screen"] is False


def test_timeline_clips_windows_to_the_local_day_and_keeps_only_this_display():
    from ttywall.core.schedules import timeline
    cfg = config({"night": {"start": "22:00", "end": "06:00", "set": {"screen": "off"}},
                  "lunch": {"start": "12:00", "end": "13:30", "displays": ["d1"], "set": {"page": "b"}},
                  "weekend": {"start": "08:00", "end": "09:00", "days": ["sat"], "set": {"page": "a"}},
                  "other": {"start": "08:00", "end": "09:00", "displays": ["d2"], "set": {"page": "a"}}})
    tl = timeline(list(cfg.schedules), "d1", TZ, at(10, 12, 30))   # 2026-03-10 is a Tuesday
    assert tl["to"] - tl["from"] == 86400 and tl["from"] == at(10, 0)
    lanes = {ln["schedule"]: ln["windows"] for ln in tl["lanes"]}
    assert set(lanes) == {"night", "lunch", "weekend"}
    assert lanes["weekend"] == []
    first, last = lanes["night"]
    assert (first["from"], first["to"], first["starts"], first["cut_before"], first["cut_after"]) == \
        (at(10, 0), at(10, 6), at(9, 22), True, False)
    assert (last["from"], last["to"], last["ends"], last["cut_before"], last["cut_after"]) == \
        (at(10, 22), at(11, 0), at(11, 6), False, True)
    assert [(w["from"], w["to"]) for w in lanes["lunch"]] == [(at(10, 12), at(10, 13, 30))]


def test_timeline_axis_marks_follow_a_daylight_saving_day():
    from ttywall.core.schedules import timeline
    tl = timeline([], "d1", TZ, at(29, 12))   # Europe/Berlin springs forward on 2026-03-29: 23 hours
    assert tl["to"] - tl["from"] == 23 * 3600
    assert [h for h, _ in tl["hours"]] == [0, 6, 12, 18, 24]
    assert tl["hours"][2][1] == at(29, 12) and tl["hours"][-1][1] == tl["to"]


def test_screensaver_schedule_sets_and_returns_to_the_setting():
    """#89: a window can start a screensaver on a display; at its end the display goes back to its setting."""
    rig = Rig(config({"quiet": {"start": "23:00", "end": "07:00", "displays": ["d1"], "set": {"screensaver": "starfield"}}}))
    rig.tick(at(10, 22, 59))
    assert "screensaver" not in rig.store.display_state("d1")
    rig.tick(at(10, 23, 1))
    assert rig.store.display_state("d1")["screensaver"] == "starfield"
    assert "screensaver" not in rig.store.display_state("d2")
    rig.tick(at(11, 7, 1))
    assert "screensaver" not in rig.store.display_state("d1")
