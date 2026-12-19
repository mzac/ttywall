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
