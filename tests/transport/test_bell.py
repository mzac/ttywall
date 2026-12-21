"""Bell on critical (#135): the server's decision (when to ring), the client's ringing, config/MQTT/web."""
from __future__ import annotations

import dataclasses

from tests.transport.test_viewers import mk, viewer
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot


def setup(keys, clock, bell="once"):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], bell=bell)
    ctl: list = []
    v, _ = viewer(ctl=ctl)
    v.caps = ("bell",)
    reg.add(v)
    ctl.clear()
    reg.render_pass()  # initialises: what is open at attach does not ring
    return store, reg, v, ctl


def crit(store, key="a", sev=Severity.CRIT):
    store.publish("src", Snapshot(items=[Item(key, key, sev)]))


def rings(ctl):
    return [c for c in ctl if "bell" in c]


def test_off_by_default_and_old_clients_are_not_sent_it(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="off")
    crit(store)
    reg.render_pass()
    assert rings(ctl) == []
    store, reg, v, ctl = setup(keys, clock)
    v.caps = ()
    crit(store)
    reg.render_pass()
    assert rings(ctl) == []


def test_once_rings_for_a_new_crit_only(keys, clock):
    store, reg, v, ctl = setup(keys, clock)
    crit(store, sev=Severity.WARN)
    reg.render_pass()
    assert rings(ctl) == []
    crit(store)
    reg.render_pass()
    assert rings(ctl) == [{"bell": {"count": 3}}]
    clock.advance(600)
    reg.render_pass()
    assert len(rings(ctl)) == 1  # once: not again
    crit(store, sev=Severity.OK)
    reg.render_pass()
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 2  # it came back: rings again


def test_already_open_at_attach_does_not_ring(keys, clock):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], bell="once")
    crit(store)
    ctl: list = []
    v, _ = viewer(ctl=ctl)
    v.caps = ("bell",)
    reg.add(v)
    reg.render_pass()
    reg.render_pass()
    assert rings(ctl) == []


def test_repeat_until_ack_and_limit(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="repeat")
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 1
    clock.advance(61)
    reg.render_pass()
    assert len(rings(ctl)) == 2
    assert store.ack_all() == 1
    clock.advance(61)
    reg.render_pass()
    assert len(rings(ctl)) == 2  # acknowledged: silent
    store, reg, v, ctl = setup(keys, clock, bell="repeat")
    crit(store)
    for _ in range(40):
        clock.advance(61)
        reg.render_pass()
    assert len(rings(ctl)) == 10


def test_never_on_a_muted_wall(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="repeat")
    store.mute(10)
    crit(store)
    for _ in range(9):
        clock.advance(61)
        reg.render_pass()
        assert store.is_muted and rings(ctl) == []  # nothing rings while muted
    clock.advance(61)
    reg.render_pass()
    assert not store.is_muted and len(rings(ctl)) == 1  # the repeat resumes for a problem still unacknowledged
    store.ack_all()
    n = len(rings(ctl))
    clock.advance(61)
    reg.render_pass()
    assert len(rings(ctl)) == n


def test_mqtt_select_overrides_the_setting(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="off")
    store.set_display_state("d1", bell="once")
    reg.render_pass()
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 1


def test_a_flapping_crit_waits_for_the_gap(keys, clock):
    store, reg, v, ctl = setup(keys, clock)
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 1
    for _ in range(3):  # back and forth within seconds: no ring each time
        clock.advance(1)
        crit(store, sev=Severity.OK)
        reg.render_pass()
        clock.advance(1)
        crit(store)
        reg.render_pass()
    assert len(rings(ctl)) == 1
    clock.advance(10)
    reg.render_pass()
    assert len(rings(ctl)) == 2  # still critical after the gap: it rings once more
    clock.advance(1)
    reg.render_pass()
    assert len(rings(ctl)) == 2


# ---- #256: quiet hours, message and timer triggers ----------------------------------------------------------


def _hhmm(clock, delta_min):
    from datetime import datetime, timezone

    t = datetime.fromtimestamp(clock() + delta_min * 60, timezone.utc)
    return t.strftime("%H:%M")


def _quiet(cfg, clock, mode="off", before=60, after=60):
    q = (int(_hhmm(clock, -before)[:2]) * 60 + int(_hhmm(clock, -before)[3:]),
         int(_hhmm(clock, after)[:2]) * 60 + int(_hhmm(clock, after)[3:]), mode)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], bell_quiet=q)


def test_quiet_hours_silence_the_bell_and_it_returns_after(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="repeat")
    _quiet(reg.config, clock)
    crit(store)
    reg.render_pass()
    assert rings(ctl) == []
    clock.advance(3 * 3600)  # the window is over
    crit(store, sev=Severity.OK)
    reg.render_pass()
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 1


def test_quiet_hours_down_to_once_stop_the_repeat(keys, clock):
    store, reg, v, ctl = setup(keys, clock, bell="repeat")
    _quiet(reg.config, clock, mode="once")
    crit(store)
    reg.render_pass()
    assert len(rings(ctl)) == 1
    clock.advance(61)
    reg.render_pass()
    assert len(rings(ctl)) == 1


def test_quiet_window_across_midnight():
    from types import SimpleNamespace
    from ttywall.core import dashboards as dash

    cfg = SimpleNamespace(timezone="UTC", displays={"d1": SimpleNamespace(bell_quiet=(22 * 60, 7 * 60, "off"))})
    at = lambda h, m: 1_700_000_000 - 1_700_000_000 % 86400 + h * 3600 + m * 60  # noqa: E731
    assert dash.bell_quiet_now(cfg, "d1", at(23, 0)) == "off"
    assert dash.bell_quiet_now(cfg, "d1", at(6, 59)) == "off"
    assert dash.bell_quiet_now(cfg, "d1", at(7, 0)) is None
    assert dash.bell_quiet_now(cfg, "d1", at(12, 0)) is None


def test_message_with_bell_rings_once_and_without_does_not(keys, clock):
    store, reg, v, ctl = setup(keys, clock)
    store.messages.post("plain")
    reg.render_pass()
    assert rings(ctl) == []
    clock.advance(1)
    store.messages.post("dinner", bell=True)
    reg.render_pass()
    assert rings(ctl) == [{"bell": {"count": 3}}]
    clock.advance(30)
    reg.render_pass()
    assert len(rings(ctl)) == 1


def test_message_bell_respects_target_off_mute_and_quiet(keys, clock):
    store, reg, v, ctl = setup(keys, clock)
    clock.advance(1)
    store.messages.post("other", bell=True, target="display:d2")
    reg.render_pass()
    assert rings(ctl) == []
    store.mute(5)
    clock.advance(1)
    store.messages.post("muted", bell=True)
    reg.render_pass()
    assert rings(ctl) == []
    store, reg, v, ctl = setup(keys, clock)
    _quiet(reg.config, clock)
    clock.advance(1)
    store.messages.post("night", bell=True)
    reg.render_pass()
    assert rings(ctl) == []
    store, reg, v, ctl = setup(keys, clock, bell="off")
    clock.advance(1)
    store.messages.post("off", bell=True)
    reg.render_pass()
    assert rings(ctl) == []


def test_message_bell_not_on_a_display_that_shows_no_messages(keys, clock):
    store, reg, v, ctl = setup(keys, clock)
    reg.config.displays["d1"] = dataclasses.replace(reg.config.displays["d1"], messages="off")
    clock.advance(1)
    store.messages.post("hidden", bell=True)
    reg.render_pass()
    assert rings(ctl) == []


def test_message_bell_flag_is_checked_and_kept():
    import pytest
    from ttywall.core.messages import MessageBoard, MessageRefused

    b = MessageBoard()
    with pytest.raises(MessageRefused):
        b.post("x", bell="yes")
    m = b.post("x", bell=True)
    assert m.public()["bell"] is True
    from ttywall.core.messages import Message
    assert Message.from_doc(m.to_doc()).bell is True


def test_finished_timer_with_bell_rings(keys, clock):
    from ttywall.core import timers as T

    store, reg, v, ctl = setup(keys, clock)
    eng = T.TimerEngine(clock)
    eng.add_listener(reg.on_timer_event)
    eng.configure("t", [T.make_def("t", {"id": "a", "kind": "timer", "duration": "5s", "bell": True}),
                        T.make_def("t", {"id": "b", "kind": "timer", "duration": "5s"})])
    eng.command("t/b", "start")
    clock.advance(6)
    eng.tick()
    reg.render_pass()
    assert rings(ctl) == []  # no bell asked
    eng.command("t/a", "start")
    clock.advance(6)
    eng.tick()
    reg.render_pass()
    assert rings(ctl) == [{"bell": {"count": 3}}]


def test_timer_bell_must_be_a_boolean():
    import pytest
    from ttywall.core import timers as T

    with pytest.raises(ValueError):
        T.make_def("t", {"id": "a", "kind": "timer", "duration": "5s", "bell": "yes"})


def test_bell_quiet_config_parses_and_refuses_bad_times():
    import pytest
    from ttywall.config import ConfigError, parse_bell_quiet

    assert parse_bell_quiet("d1", {"from": "22:00", "to": "07:30"}) == (1320, 450, "off")
    assert parse_bell_quiet("d1", None) is None
    for bad in ({"from": "22:00"}, {"from": "25:00", "to": "07:00"}, {"from": "22:00", "to": "7:00", "mode": "repeat"}):
        with pytest.raises(ConfigError):
            parse_bell_quiet("d1", bad)


def test_pattern_per_display(keys, clock):
    """#543: BEL count, repeat interval and repeat limit come from displays.<id>.bell_pattern."""
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], bell="repeat", bell_pattern=(2, 20, 2))
    ctl: list = []
    v, _ = viewer(ctl=ctl)
    v.caps = ("bell",)
    reg.add(v)
    reg.render_pass()
    ctl.clear()
    crit(store)
    reg.render_pass()
    assert rings(ctl) == [{"bell": {"count": 2}}]
    clock.advance(15)
    reg.render_pass()
    assert len(rings(ctl)) == 1  # not yet: every 20 s
    clock.advance(10)
    reg.render_pass()
    assert len(rings(ctl)) == 2
    clock.advance(100)
    reg.render_pass()
    assert len(rings(ctl)) == 2  # max 2 rings per episode


def test_pattern_parse():
    import pytest
    from ttywall.config import ConfigError, parse_bell_pattern

    assert parse_bell_pattern("d", None) == (3, 60, 10)
    assert parse_bell_pattern("d", {"count": 1, "every": 30}) == (1, 30, 10)
    for bad in ({"count": 9}, {"every": 5}, {"max": 0}, {"x": 1}, {"count": True}):
        with pytest.raises(ConfigError):
            parse_bell_pattern("d", bad)
