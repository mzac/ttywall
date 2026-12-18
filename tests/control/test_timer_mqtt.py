"""Timers over MQTT (#105): discovery, state, commands, the finished event, quick timer."""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import FakeClock
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.control.mqtt import (MqttBridge, discovery_messages, parse_command, state_messages, timer_messages, _quant)
from ttywall.core import timers as T
from ttywall.core.state import Store

from .helpers import FakeRegistry

TIMERS = [
    {"id": "tea", "label": "Tea", "kind": "timer", "duration": "3m"},
    {"id": "watch", "kind": "stopwatch"},
    {"id": "launch", "label": "Launch", "kind": "countdown", "target": "2040-01-01 00:00"},
]


@pytest.fixture
def world():
    cfg = build_config({
        "plugins": [{"id": "tm", "type": "timer", "timers": TIMERS}],
        "pages": {"main": {"boxes": []}}, "displays": {"desk-1": {}},
        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}})
    clk = FakeClock()
    store = Store(clock=clk)
    eng = T.TimerEngine(clk)
    eng.configure("tm", T.parse_defs("tm", {"timers": TIMERS}))
    ctl = StoreController(store, None)
    ctl.timers = eng
    return cfg, store, eng, ctl, clk


def uids(cfg):
    return {json.loads(p)["unique_id"]: (t, json.loads(p)) for t, p, _ in discovery_messages(cfg)}


def test_discovery_entities_per_kind(world):
    cfg, *_ = world
    e = uids(cfg)
    tea = {k for k in e if k.startswith("ttywall_timer_tm_tea_")}
    assert {k.rsplit("_", 1)[-1] for k in tea if k.endswith(("_end", "_remaining", "_status", "_running", "_finished",
                                                              "_start", "_pause", "_resume", "_cancel", "_minutes",
                                                              "_label"))} >= {"end", "remaining", "status", "running",
                                                                              "finished", "start", "pause", "resume",
                                                                              "cancel", "minutes", "label"}
    assert "ttywall_timer_tm_tea_start_minutes" in e
    t, end = e["ttywall_timer_tm_tea_end"]
    assert t == "homeassistant/sensor/ttywall_timer_tm_tea/ttywall_timer_tm_tea_end/config"
    assert end["device_class"] == "timestamp" and end["state_topic"] == "ttywall/timer/tm/tea/state"
    assert end["device"]["via_device"] == "ttywall" and end["availability"] == [{"topic": "ttywall/availability"}]
    assert e["ttywall_timer_tm_tea_finished"][1]["event_types"] == ["finished"]
    assert e["ttywall_timer_tm_tea_minutes"][1]["command_topic"] == "ttywall/timer/tm/tea/minutes/set"
    # a stopwatch: elapsed, reset; no minutes. a countdown: sensors only
    assert "ttywall_timer_tm_watch_elapsed" in e and "ttywall_timer_tm_watch_minutes" not in e
    assert e["ttywall_timer_tm_watch_cancel"][1]["name"] == "Reset"
    assert "ttywall_timer_tm_launch_end" in e and "ttywall_timer_tm_launch_start" not in e
    # the quick timer on the server device
    assert {"ttywall_quick_label", "ttywall_quick_minutes", "ttywall_quick_start"} <= set(e)
    assert len({t for t, _ in e.values()}) == len(e)     # unique topics


def test_no_timer_source_no_entities():
    cfg = build_config({"pages": {"main": {"boxes": []}}, "displays": {"d": {}}, "mqtt": {"host": "192.0.2.10"}})
    assert not any("_timer_" in t or "quick" in t for t, _, _ in discovery_messages(cfg))


def test_state_messages(world):
    cfg, store, eng, ctl, clk = world
    msgs = {t: p for t, p, r in state_messages(cfg, store, None, 30, eng, {"tm/tea": 7}, ("Pasta", 12))}
    assert json.loads(msgs["ttywall/timer/tm/tea/state"]) == {"label": "Tea", "remaining": 180, "running": "OFF",
                                                              "status": "idle", "end": None}
    assert msgs["ttywall/timer/tm/tea/minutes/state"] == "7" and msgs["ttywall/timer/tm/tea/label/state"] == "Tea"
    assert msgs["ttywall/quick_label/state"] == "Pasta" and msgs["ttywall/quick_minutes/state"] == "12"
    ctl.timer_command("tm/tea", "start")
    msgs = {t: json.loads(p) for t, p, r in state_messages(cfg, store, None, 30, eng) if "/state" in t and "tea/state" in t}
    st = msgs["ttywall/timer/tm/tea/state"]
    assert st["status"] == "running" and st["running"] == "ON" and st["end"].startswith("1970")
    ctl.timer_command("tm/watch", "start")
    clk.t += 125
    w = json.loads(dict((t, p) for t, p, r in state_messages(cfg, store, None, 30, eng))["ttywall/timer/tm/watch/state"])
    assert w["elapsed"] == 120 and w["status"] == "running"


def test_quantised_seconds():
    assert [_quant(x) for x in (0, 0.2, 45, 61, 95, 601, 3601)] == [0, 1, 45, 70, 100, 660, 3660]


def test_parse_timer_commands(world):
    cfg, *_ = world
    p = lambda topic, payload: parse_command(cfg, topic, payload)   # noqa: E731
    assert p("ttywall/timer/tm/tea/start/set", "PRESS").value == ("tm/tea", "start", None)
    assert p("ttywall/timer/tm/tea/start/set", "go") is None
    assert p("ttywall/timer/tm/tea/minutes/set", "7").value == ("tm/tea", "minutes", 7.0)
    assert p("ttywall/timer/tm/tea/minutes/set", "0") is None and p("ttywall/timer/tm/tea/minutes/set", "x") is None
    assert p("ttywall/timer/tm/tea/label/set", "Green tea").value == ("tm/tea", "label", "Green tea")
    assert p("ttywall/timer/tm/watch/minutes/set", "5") is None          # a stopwatch has no minutes
    assert p("ttywall/timer/tm/launch/start/set", "PRESS") is None       # a countdown has no commands
    assert p("ttywall/timer/tm/nope/start/set", "PRESS") is None and p("ttywall/timer/zz/tea/start/set", "PRESS") is None
    assert p("ttywall/quick_minutes/set", "15").value == 15.0 and p("ttywall/quick_minutes/set", "5000") is None
    assert p("ttywall/quick_label/set", "Pasta").value == "Pasta" and p("ttywall/quick_start/set", "PRESS")


def test_bridge_commands_through_the_controller(world):
    cfg, store, eng, ctl, clk = world
    b = MqttBridge(cfg, store, FakeRegistry(), ctl)
    assert b.handle_message("ttywall/timer/tm/tea/minutes/set", b"10")
    assert b.handle_message("ttywall/timer/tm/tea/start_minutes/set", b"PRESS")
    assert eng.row(eng.get("tm/tea"))["end"] == clk.t + 600 and eng.state("tm/tea")["by"] == "MQTT command"
    assert b.handle_message("ttywall/timer/tm/tea/pause/set", b"PRESS")
    assert eng.row(eng.get("tm/tea"))["state"] == "paused"
    assert not b.handle_message("ttywall/timer/tm/tea/pause/set", b"PRESS")     # not running: refused, no crash
    assert b.handle_message("ttywall/timer/tm/tea/start/set", b"PRESS")          # the latest wins: default 3 min
    assert eng.row(eng.get("tm/tea"))["end"] == clk.t + 180
    assert b.handle_message("ttywall/timer/tm/tea/label/set", b"Green tea")
    assert eng.row(eng.get("tm/tea"))["label"] == "Green tea"
    b.handle_message("ttywall/quick_label/set", b"Pasta")
    b.handle_message("ttywall/quick_minutes/set", b"12")
    assert b.handle_message("ttywall/quick_start/set", b"PRESS")
    q = [d for d in eng.defs("tm") if d.quick][0]
    assert q.label == "Pasta" and eng.row(q)["end"] == clk.t + 720


async def test_finished_event_is_published(world):
    cfg, store, eng, ctl, clk = world
    b = MqttBridge(cfg, store, FakeRegistry(), ctl)
    sent = []

    class C:
        async def publish(self, topic, payload, qos=0, retain=False):
            sent.append((topic, payload, retain))

    ctl.timer_command("tm/tea", "start")
    ctl.quick_timer("Pasta", 60)
    clk.t += 200
    await b._publish_state(C())
    ev = [(t, json.loads(p), r) for t, p, r in sent if t.endswith(("/event", "/timer_event"))]
    assert ("ttywall/timer/tm/tea/event", "tm/tea") in [(t, d["timer"]) for t, d, r in ev]
    assert ("ttywall/timer_event", "tm/q1") in [(t, d["timer"]) for t, d, r in ev]   # quick: only the general topic
    assert not any(t.endswith("q1/event") for t, _, _ in ev)
    assert all(not r for *_, r in ev) and all(d["event_type"] == "finished" for _, d, _ in ev)
    sent.clear()
    await b._publish_state(C())
    assert not [1 for t, *_ in sent if t.endswith("event")]                           # once


def test_quick_timer_entities_with_an_empty_timer_source():
    """Quick timers need a timer source, not a defined timer: an empty source still gets them; no source, none."""
    base = {"pages": {"main": {"boxes": []}}, "mqtt": {"host": "192.0.2.10", "instance": "ttywall"}}
    empty = build_config({**base, "plugins": [{"id": "tm", "type": "timer"}]})
    e = uids(empty)
    assert {"ttywall_quick_label", "ttywall_quick_minutes", "ttywall_quick_start"} <= set(e)
    assert not any(k.startswith("ttywall_timer_") for k in e)
    assert not any("quick" in k for k in uids(build_config(base)))
    eng = T.TimerEngine(FakeClock())
    topics = {t for t, _, _ in timer_messages(empty, eng, {}, ("Timer", 5.0))}
    assert topics == {"ttywall/quick_label/state", "ttywall/quick_minutes/state"}
