"""M11: the MQTT entities of dashboards, themes and schedules (docs/architecture.md 5.2)."""

from __future__ import annotations

import json

import pytest

from tests.conftest import FakeClock
from ttywall.core import screensaver as ss
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.control.mqtt import MqttBridge, discovery_messages, parse_command, state_messages
from ttywall.core.state import Store

from .helpers import FakeController, FakeRegistry


@pytest.fixture
def world():
    cfg = build_config({
        "pages": {"main": {"boxes": []}, "net": {"boxes": []}, "k8s": {"boxes": []}},
        "dashboards": {"day": {"pages": ["main", "net"]}, "ops": {"pages": ["k8s"], "theme": "amber"}},
        "themes": {"mine": {"palette": ["000000"] * 16}},
        "displays": {"desk-1": {"dashboard": "day"}, "wall": {}},
        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"},
    })
    return cfg, Store(clock=FakeClock()), FakeRegistry()


def by_uid(cfg):
    return {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}


def test_dashboard_theme_and_schedules_entities(world):
    cfg, *_ = world
    e = by_uid(cfg)
    assert e["ttywall_desk-1_dashboard"]["options"] == ["day", "ops"]
    assert e["ttywall_desk-1_dashboard"]["command_topic"] == "ttywall/display/desk-1/dashboard/set"
    assert e["ttywall_desk-1_theme"]["options"] == ["dark16", "light16", "high-contrast", "amber", "green",
                                                    "red", "colour-blind", "console", "mine"]
    assert e["ttywall_wall_schedules"]["payload_on"] == "ON"
    assert e["ttywall_desk-1_rotate"]["command_topic"].endswith("/rotate/set")  # already there since M4
    # the page select lists every page a command or schedule could switch to
    assert e["ttywall_desk-1_page"]["options"] == ["main", "net", "k8s"]
    for uid in ("ttywall_desk-1_dashboard", "ttywall_desk-1_theme", "ttywall_desk-1_schedules"):
        assert [a["topic"] for a in e[uid]["availability"]] == ["ttywall/availability", "ttywall/display/desk-1/availability"]


def test_no_dashboard_select_without_dashboards():
    cfg = build_config({"pages": {"a": {"boxes": []}}, "displays": {"d": {}}})
    e = by_uid(cfg)
    assert "ttywall_d_dashboard" not in e and "ttywall_d_theme" in e


def test_state_of_the_new_entities(world):
    cfg, store, reg = world
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/dashboard/state"] == "day"
    assert m["ttywall/display/desk-1/theme/state"] == "dark16"
    assert m["ttywall/display/desk-1/schedules/state"] == "ON"
    assert "ttywall/display/wall/dashboard/state" not in m  # none assigned: no value to publish
    store.set_display_state("desk-1", dashboard="ops", schedules=False)
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/dashboard/state"] == "ops"
    assert m["ttywall/display/desk-1/theme/state"] == "amber"  # the dashboard's theme
    assert m["ttywall/display/desk-1/schedules/state"] == "OFF"
    reg.add("desk-1", page="k8s")
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/page/state"] == "k8s"


@pytest.mark.parametrize("topic,payload,ok", [
    ("ttywall/display/desk-1/dashboard/set", "ops", True),
    ("ttywall/display/desk-1/dashboard/set", "nope", False),
    ("ttywall/display/desk-1/theme/set", "mine", True),
    ("ttywall/display/desk-1/theme/set", "amber", True),
    ("ttywall/display/desk-1/theme/set", "nope", False),
    ("ttywall/display/desk-1/schedules/set", "OFF", True),
    ("ttywall/display/desk-1/schedules/set", "maybe", False),
    ("ttywall/display/desk-1/page/set", "k8s", True),
    ("ttywall/display/nowhere/theme/set", "amber", False),
])
def test_commands_are_checked(world, topic, payload, ok):
    assert (parse_command(world[0], topic, payload) is not None) is ok


def test_commands_reach_the_controller_and_are_stamped_as_mqtt(world):
    cfg, store, reg = world
    fake = FakeController()
    b = MqttBridge(cfg, store, reg, fake)
    assert b.handle_message("ttywall/display/desk-1/dashboard/set", b"ops")
    assert b.handle_message("ttywall/display/desk-1/theme/set", b"amber")
    assert b.handle_message("ttywall/display/desk-1/schedules/set", b"OFF")
    assert fake.calls == [("set_dashboard", "desk-1", "ops"), ("set_theme", "desk-1", "amber"),
                          ("set_schedules", "desk-1", False)]
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    real.handle_message("ttywall/display/desk-1/theme/set", b"amber")
    real.handle_message("ttywall/display/desk-1/screen/set", b"OFF")
    assert store.display_state("desk-1")["theme"] == "amber"
    assert store.display_prov("desk-1")["theme"]["by"] == "MQTT command"
    assert store.display_prov("desk-1")["screen"]["by"] == "MQTT command"


async def test_a_reload_without_dashboards_removes_the_dashboard_select(world, monkeypatch):
    """5.1: an entity that is no longer announced gets an empty retained config (not only a deleted display's)."""
    cfg, store, reg = world
    b = MqttBridge(cfg, store, reg, FakeController())
    sent: list[tuple[str, object]] = []

    class Client:
        async def publish(self, topic, payload, qos=0, retain=False):
            sent.append((topic, payload))

    async def announce(client):
        pass

    b._client = Client()
    monkeypatch.setattr(b, "_announce", announce)
    new = build_config({
        "pages": {"main": {"boxes": []}, "net": {"boxes": []}, "k8s": {"boxes": []}},
        "displays": {"desk-1": {}},
        "mqtt": {"host": "192.0.2.10", "instance": "ttywall"},
    })
    await b.reconfigure(new)
    cleared = {t for t, p in sent if p == b""}
    assert "homeassistant/select/ttywall_desk-1/ttywall_desk-1_dashboard/config" in cleared
    assert "homeassistant/select/ttywall_wall/ttywall_wall_dashboard/config" in cleared  # the display that is gone
    assert "homeassistant/switch/ttywall_wall/ttywall_wall_screen/config" in cleared
    assert not any("desk-1_theme" in t or "desk-1_screen" in t for t in cleared)  # still announced


def test_display_mode_entity_text_is_the_default(world):
    """D26: a select with text|graphics per display; its state is the effective mode, the command is an override."""
    cfg, store, reg = world
    e = by_uid(cfg)["ttywall_desk-1_mode"]
    assert e["options"] == ["text", "graphics"]
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/mode/state"] == "text"
    assert parse_command(cfg, "ttywall/display/desk-1/mode/set", "graphics") is not None
    assert parse_command(cfg, "ttywall/display/desk-1/mode/set", "3d") is None
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message("ttywall/display/desk-1/mode/set", b"graphics")
    assert store.display_state("desk-1")["mode"] == "graphics"
    assert store.display_prov("desk-1")["mode"]["by"] == "MQTT command"
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/mode/state"] == "graphics"


def test_lock_vt_switch_per_display(world):
    """#272: a switch per display; ON refuses console switching; the state is the effective value."""
    cfg, store, reg = world
    e = by_uid(cfg)["ttywall_desk-1_lock_vt"]
    assert e["payload_on"] == "ON" and e["name"] == "Lock console switching"
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/lock_vt/state"] == "OFF"
    assert parse_command(cfg, "ttywall/display/desk-1/lock_vt/set", "ON") is not None
    assert parse_command(cfg, "ttywall/display/desk-1/lock_vt/set", "maybe") is None
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message("ttywall/display/desk-1/lock_vt/set", b"ON")
    assert store.display_state("desk-1")["lock_vt"] is True
    m = {t: p for t, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/lock_vt/state"] == "ON"


def test_bell_quiet_entities_override_the_setting(world):
    """#442: text from/to + select mode per display; empty text goes back to the configured value."""
    cfg, store, reg = world
    e = by_uid(cfg)
    assert e["ttywall_desk-1_bell_quiet_from"]["command_topic"] == "ttywall/display/desk-1/bell_quiet_from/set"
    assert e["ttywall_desk-1_bell_quiet_to"]["pattern"]
    assert e["ttywall_desk-1_bell_quiet_mode"]["options"] == ["off", "once"]
    t = "ttywall/display/desk-1/bell_quiet_%s/set"
    assert parse_command(cfg, t % "from", "25:00") is None
    assert parse_command(cfg, t % "from", "7:5") is None
    assert parse_command(cfg, t % "mode", "repeat") is None
    assert parse_command(cfg, t % "from", "22:00").value == "22:00"
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/bell_quiet_from/state"] == ""
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message(t % "from", b"22:00")
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/bell_quiet_from/state"] == "22:00"   # shown before "to" is set too
    assert m["ttywall/display/desk-1/bell_quiet_to/state"] == ""
    for part, val in (("to", "07:00"), ("mode", "once")):
        assert real.handle_message(t % part, val.encode())
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/bell_quiet_from/state"] == "22:00"
    assert m["ttywall/display/desk-1/bell_quiet_to/state"] == "07:00"
    assert m["ttywall/display/desk-1/bell_quiet_mode/state"] == "once"
    from ttywall.core.dashboards import bell_quiet_now
    day = 1_700_000_000 - 1_700_000_000 % 86400
    assert bell_quiet_now(cfg, "desk-1", day + 23 * 3600, store.display_state("desk-1")) == "once"
    assert bell_quiet_now(cfg, "desk-1", day + 12 * 3600, store.display_state("desk-1")) is None
    assert real.handle_message(t % "from", b"")  # back to the setting: no start, no quiet hours
    assert bell_quiet_now(cfg, "desk-1", day + 23 * 3600, store.display_state("desk-1")) is None


def test_screensaver_select(world):
    """#89: a select per display with the saver names, off and random; the state is the style in force."""
    cfg, store, reg = world
    e = by_uid(cfg)["ttywall_desk-1_screensaver"]
    assert e["options"] == ["off", "rain", "starfield", "wireframe", "flyby", "bounce", "life", "pipes", "fire", "plasma", "maze", "aquarium", "clock", "fireworks", "snow", "boids", "polylines", "ant", "sort", "scribe", "orb",
                            *[f"page:{n}" for n in cfg.pages], "random"]  # every page can be a screensaver (#905)
    assert e["command_topic"] == "ttywall/display/desk-1/screensaver/set"
    t = "ttywall/display/desk-1/screensaver/set"
    assert parse_command(cfg, t, "disco") is None
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/screensaver/state"] == "off"
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message(t, b"rain")
    assert store.display_state("desk-1")["screensaver"] == "rain"
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/screensaver/state"] == "rain"


def test_dashboard_buttons_discovery_and_parse(world):
    cfg, *_ = world
    e = by_uid(cfg)
    for name, label in (("next_dashboard", "Next dashboard"), ("prev_dashboard", "Previous dashboard")):
        ent = e[f"ttywall_desk-1_{name}"]
        assert ent["name"] == label and ent["payload_press"] == "PRESS"
        assert ent["command_topic"] == f"ttywall/display/desk-1/{name}/set"
        assert len(ent["availability"]) == 2
        c = parse_command(cfg, f"ttywall/display/desk-1/{name}/set", "PRESS")
        assert (c.name, c.display) == (name, "desk-1")
        assert parse_command(cfg, f"ttywall/display/desk-1/{name}/set", "ON") is None
    cfg2 = build_config({"pages": {"a": {"boxes": []}}, "displays": {"d": {}}})
    assert "ttywall_d_next_dashboard" not in by_uid(cfg2)


def test_dashboard_buttons_cycle_through_the_controller(world):
    cfg, store, reg = world
    b = MqttBridge(cfg, store, reg)
    # desk-1 is assigned "day"; wraps both ways; origin of the override is mqtt
    assert b.handle_message("ttywall/display/desk-1/next_dashboard/set", b"PRESS")
    assert store.display_state("desk-1")["dashboard"] == "ops"
    b.handle_message("ttywall/display/desk-1/next_dashboard/set", b"PRESS")
    assert store.display_state("desk-1")["dashboard"] == "day"
    b.handle_message("ttywall/display/desk-1/prev_dashboard/set", b"PRESS")
    assert store.display_state("desk-1")["dashboard"] == "ops"
    # a display without an assignment starts from the first / last
    b.handle_message("ttywall/display/wall/next_dashboard/set", b"PRESS")
    assert store.display_state("wall")["dashboard"] == "day"


def test_screensaver_option_entities(world):  # #556
    cfg, store, reg = world
    ents = by_uid(cfg)
    for k in ("ss_after", "ss_resume_after", "ss_blocked_acked"):
        assert f"ttywall_desk-1_{k}" in ents
    t = "ttywall/display/desk-1/%s/set"
    assert parse_command(cfg, t % "ss_after", "x") is None
    assert parse_command(cfg, t % "ss_after", "2000") is None
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message(t % "ss_after", b"3")
    assert real.handle_message(t % "ss_blocked_acked", b"ON")
    m = {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}
    assert m["ttywall/display/desk-1/ss_after/state"] == "3"
    assert m["ttywall/display/desk-1/ss_blocked_acked/state"] == "ON"


def test_screensaver_finer_option_entities(world):  # #556
    cfg, store, reg = world
    ents = by_uid(cfg)
    kinds = {"ss_interrupt_on": "options", "ss_playlist": "max", "ss_every": "max", "ss_allow_heavy": "payload_on"}
    for k, field in kinds.items():
        e = ents[f"ttywall_desk-1_{k}"]
        assert e["enabled_by_default"] is False and e["entity_category"] == "config" and field in e
    t = "ttywall/display/desk-1/%s/set"
    for entity, bad in (("ss_interrupt_on", "key, problem"), ("ss_playlist", "rain, nope"), ("ss_every", "2000"),
                        ("ss_allow_heavy", "maybe")):
        assert parse_command(cfg, t % entity, bad) is None

    def state(k):
        return {t_: p for t_, p, _ in state_messages(cfg, store, reg, 15)}[f"ttywall/display/desk-1/{k}/state"]

    assert state("ss_interrupt_on") == "problem, message, key"
    assert state("ss_playlist") == "all" and state("ss_allow_heavy") == "OFF" and state("ss_every") == "0"
    real = MqttBridge(cfg, store, reg, StoreController(store, None))
    assert real.handle_message(t % "ss_interrupt_on", b"key")
    assert real.handle_message(t % "ss_playlist", b"rain, snow,rain")
    assert real.handle_message(t % "ss_every", b"5")
    assert real.handle_message(t % "ss_allow_heavy", b"ON")
    assert [state(k) for k in kinds] == ["key", "rain,snow", "5", "ON"]
    s = ss.settings(cfg, "desk-1", store.display_state("desk-1"))
    assert (s.interrupt_on, s.playlist, s.every, s.allow_heavy) == (("key",), ("rain", "snow"), 5.0, True)
    assert real.handle_message(t % "ss_interrupt_on", b"nothing")
    assert ss.settings(cfg, "desk-1", store.display_state("desk-1")).interrupt_on == ()
    assert real.handle_message(t % "ss_playlist", b"")  # empty: back to the configured playlist
    assert "ss_playlist" not in store.display_state("desk-1")


def test_playlist_text_keeps_whole_names():
    assert ss.playlist_text(()) == "all"
    assert ss.playlist_text(("rain", "snow"), 8) == "rain"
