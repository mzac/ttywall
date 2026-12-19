"""Console switching lock (#272): the server sends the effective setting at attach and on change."""
from __future__ import annotations

import dataclasses

from tests.transport.test_viewers import mk, viewer
from ttywall.core.dashboards import effective_vt_lock


def setup(keys, clock, lock=False, caps=("vtlock",)):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], lock_vt=lock)
    ctl: list = []
    v, _ = viewer(ctl=ctl)
    v.caps = caps
    reg.add(v)
    return store, cfg, reg, v, ctl


def sent(ctl):
    return [c["vt_lock"] for c in ctl if "vt_lock" in c]


def test_sent_at_attach_and_on_change(keys, clock):
    store, cfg, reg, v, ctl = setup(keys, clock)
    assert sent(ctl) == [False]
    store.set_display_state("d1", lock_vt=True)
    reg.refresh("d1")
    reg.refresh("d1")  # unchanged: not sent again
    assert sent(ctl) == [False, True]
    store.clear_display_state("d1", "lock_vt")
    reg.refresh("d1")
    assert sent(ctl) == [False, True, False]


def test_setting_and_override(keys, clock):
    store, cfg, reg, v, ctl = setup(keys, clock, lock=True)
    assert sent(ctl) == [True]
    assert effective_vt_lock(cfg, {}, "d1") is True
    assert effective_vt_lock(cfg, {"lock_vt": False}, "d1") is False
    assert effective_vt_lock(cfg, {}, "nope") is False


def test_old_clients_are_not_sent_it(keys, clock):
    store, cfg, reg, v, ctl = setup(keys, clock, lock=True, caps=())
    store.set_display_state("d1", lock_vt=False)
    reg.refresh("d1")
    assert sent(ctl) == []


def test_status_fields_are_booleans_or_dropped():
    from ttywall.transport.displayws import _clean_status

    assert _clean_status({"vt_lock": True, "vt_lock_local": True}) == {"vt_lock": True, "vt_lock_local": True}
    assert _clean_status({"vt_lock": "yes", "vt_lock_local": 1}) == {}


def test_status_net_checks_are_validated():
    from ttywall.transport.displayws import _clean_status

    good = {"clock": True, "gateway": False, "dns": True, "link": "eth0 up, ethernet 1000 Mb/s"}
    assert _clean_status({"net": good})["net"] == good
    assert _clean_status({"net": {"clock": "yes", "gateway": 1, "x": True, "link": "a\x1b[31mb" + "z" * 200}})["net"] == {
        "link": "a[31mb" + "z" * 74}
    for bad in ("up", [], {}, {"clock": None}, {"link": ""}):
        assert "net" not in _clean_status({"net": bad})


def test_status_time_is_cleaned():
    from ttywall.transport.displayws import _clean_status

    assert "time" not in _clean_status({"time": "x"}) and "time" not in _clean_status({"time": -12})
