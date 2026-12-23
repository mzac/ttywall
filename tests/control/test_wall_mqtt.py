"""Video wall entities and commands over MQTT (#134)."""
from __future__ import annotations

import json

from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.control.mqtt import discovery_messages, parse_command, state_messages
from ttywall.core.state import Store

from .helpers import FakeRegistry

CFG = build_config({
    "displays": {"a": {"pages": ["p1", "p2"]}, "b": {}, "c": {}, "e": {}},
    "pages": {"p1": {"boxes": []}, "p2": {"boxes": []}},
    "walls": {"lobby": {"grid": [["a", "b"]]}, "fixed": {"grid": [["c"]], "page": "p2"},
              "off": {"grid": [["e"]], "enabled": False}},
    "mqtt": {"host": "192.0.2.10", "instance": "ttywall"},
})


def test_discovery_has_a_device_per_enabled_wall():
    msgs = {t: json.loads(p) for t, p, _ in discovery_messages(CFG)}
    screen = msgs["homeassistant/switch/ttywall_wall_lobby/ttywall_wall_lobby_screen/config"]
    assert screen["command_topic"] == "ttywall/wall/lobby/screen/set"
    assert screen["device"]["via_device"] == "ttywall"
    page = msgs["homeassistant/select/ttywall_wall_lobby/ttywall_wall_lobby_page/config"]
    assert page["options"] == ["p1", "p2"]
    fixed = msgs["homeassistant/select/ttywall_wall_fixed/ttywall_wall_fixed_page/config"]
    assert fixed["options"] == ["p2"]
    assert not [t for t in msgs if "wall_off" in t]  # a wall that is switched off has no device
    uids = [m["unique_id"] for m in msgs.values()]
    assert len(uids) == len(set(uids))


def test_commands_parse():
    assert parse_command(CFG, "ttywall/wall/lobby/screen/set", "off").value == ("screen", False)
    assert parse_command(CFG, "ttywall/wall/lobby/page/set", "p2").value == ("page", "p2")
    assert parse_command(CFG, "ttywall/wall/lobby/page/set", "nope") is None
    assert parse_command(CFG, "ttywall/wall/lobby/identify/set", "PRESS").value == ("identify", None)
    assert parse_command(CFG, "ttywall/wall/lobby/identify/set", "x") is None
    assert parse_command(CFG, "ttywall/wall/lobby/rotate/set", "OFF").value == ("rotate", False)
    assert parse_command(CFG, "ttywall/wall/off/screen/set", "ON") is None
    assert parse_command(CFG, "ttywall/wall/none/screen/set", "ON") is None
    assert parse_command(CFG, "ttywall/wall/lobby/theme/set", "dark16") is None


def test_state(clock):
    store, reg = Store(clock=clock), FakeRegistry()
    reg.add("a", page="p2")
    m = {t: p for t, p, _ in state_messages(CFG, store, reg, 15)}
    d = json.loads(m["ttywall/wall/lobby/state"])
    assert d["connected"] == 1 and d["members"] == ["a"]
    assert m["ttywall/wall/lobby/page/state"] == "p2"
    assert m["ttywall/wall/lobby/screen/state"] == "ON"
    assert m["ttywall/wall/fixed/page/state"] == "p2"
    assert "ttywall/wall/off/state" not in m


class Viewers:
    def __init__(self):
        self.calls = []

    def command_screen(self, d, on):
        self.calls.append(("screen", d, on))
        return True

    def command_page(self, d, p):
        self.calls.append(("page", d, p))
        return True

    def command_identify(self, d):
        self.calls.append(("identify", d))
        return True

    def get(self, d):
        return None


def test_wall_command_reaches_every_member(clock):
    store, v = Store(clock=clock), Viewers()
    c = StoreController(store, v)
    c.wall_command(CFG.walls["lobby"], "screen", False)
    c.wall_command(CFG.walls["lobby"], "page", "p2")
    c.wall_command(CFG.walls["lobby"], "identify")
    assert v.calls == [("screen", "a", False), ("screen", "b", False), ("page", "a", "p2"), ("page", "b", "p2"),
                       ("identify", "a"), ("identify", "b")]
    assert store.display_state("b")["screen"] is False and store.display_state("b")["page"] == "p2"
    try:
        c.wall_command(CFG.walls["fixed"], "page", "p1")
    except ValueError as e:
        assert "fixed page" in str(e)
    else:
        raise AssertionError("a fixed page refuses page commands")
