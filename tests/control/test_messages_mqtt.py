"""MQTT side of the message board (#130): discovery, the JSON/plain command topic, state."""
from __future__ import annotations

import json

import pytest

from tests.conftest import FakeClock
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.control.mqtt import MqttBridge, discovery_messages, parse_command, state_messages
from ttywall.core.state import Store

from .helpers import FakeRegistry


@pytest.fixture
def world():
    cfg = build_config({
        "pages": {"main": {"boxes": []}}, "dashboards": {"day": {"pages": ["main"]}},
        "displays": {"desk-1": {"dashboard": "day"}, "wall": {}},
        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"},
    })
    store = Store(clock=FakeClock())
    ctl = StoreController(store, None)
    audit = []
    ctl.audit = lambda *a: audit.append(a)
    return cfg, store, MqttBridge(cfg, store, FakeRegistry(), ctl), audit


def test_discovery_text_entities():
    cfg = build_config({"displays": {"desk-1": {}}, "mqtt": {"host": "192.0.2.10"}})
    got = {json.loads(p)["unique_id"]: (t, json.loads(p)) for t, p, _ in discovery_messages(cfg)}
    t, e = got["ttywall_message"]
    assert "/text/" in t and e["command_topic"] == "ttywall/message/set" and e["state_topic"] == "ttywall/message/state"
    assert got["ttywall_desk-1_message"][1]["command_topic"] == "ttywall/display/desk-1/message/set"
    assert got["ttywall_clear_messages"][1]["payload_press"] == "PRESS"
    assert "ttywall_messages" in got


def test_plain_text_to_a_display_targets_it(world):
    cfg, store, bridge, audit = world
    assert bridge.handle_message("ttywall/display/wall/message/set", "Dinner's ready")
    (m,) = store.messages.active()
    assert (m.text, m.severity, m.target, m.origin, m.by) == ("Dinner's ready", "info", "display:wall", "mqtt", "MQTT command")
    assert audit and audit[0][1] == "message_post"


def test_json_on_the_server_topic_sets_everything(world):
    cfg, store, bridge, _ = world
    doc = {"text": "Change window", "title": "Network", "severity": "warn", "ttl": 900, "target": "dashboard:day", "flash": True}
    assert bridge.handle_message("ttywall/message/set", json.dumps(doc))
    (m,) = store.messages.active()
    assert (m.title, m.severity, m.target, m.flash) == ("Network", "warn", "dashboard:day", True)
    assert m.expires - m.created == 900


def test_display_topic_forces_its_display(world):
    cfg, store, bridge, _ = world
    bridge.handle_message("ttywall/display/wall/message/set", json.dumps({"text": "x", "target": "all"}))
    assert store.messages.active()[0].target == "display:wall"


@pytest.mark.parametrize("payload", ["", "   ", "{not json", json.dumps({"title": "no text"}), json.dumps({"text": "a", "evil": 1}),
                                     json.dumps({"text": "a", "severity": "loud"}), json.dumps({"text": "a", "target": "display:nope"}),
                                     "x" * 3000])
def test_bad_payloads_post_nothing(world, payload):
    cfg, store, bridge, _ = world
    assert bridge.handle_message("ttywall/message/set", payload) is False
    assert store.messages.active() == []


def test_clear_button(world):
    cfg, store, bridge, _ = world
    bridge.handle_message("ttywall/message/set", "a")
    bridge.handle_message("ttywall/message/set", "b")
    assert bridge.handle_message("ttywall/clear_messages/set", "PRESS") and store.messages.active() == []
    assert parse_command(cfg, "ttywall/clear_messages/set", "nope") is None


def test_state_topics(world):
    cfg, store, bridge, _ = world
    bridge.handle_message("ttywall/display/wall/message/set", "For the wall")
    m = {t: p for t, p, _ in state_messages(cfg, store, FakeRegistry(), 15)}
    assert m["ttywall/message/state"] == "For the wall"
    assert m["ttywall/display/wall/message/state"] == "For the wall"
    assert m["ttywall/display/desk-1/message/state"] == ""
    assert json.loads(m["ttywall/state"])["messages"] == 1


def test_retained_post_or_clear_is_ignored(world):
    """A retained command would post again on every reconnect and restart (posts are not idempotent)."""
    cfg, store, bridge, audit = world
    assert bridge.handle_message("ttywall/message/set", "stale", retain=True) is False
    assert store.messages.active() == [] and audit == []
    bridge.handle_message("ttywall/message/set", "kept")
    assert bridge.handle_message("ttywall/clear_messages/set", "PRESS", retain=True) is False
    assert [m.text for m in store.messages.active()] == ["kept"]
    assert bridge.handle_message("ttywall/flashing/set", "ON", retain=True)   # other commands keep working retained
