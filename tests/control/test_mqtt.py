from __future__ import annotations

import asyncio
import json

import pytest

from ttywall.control.mqtt import (
    MqttBridge, Names, discovery_messages, ident, load_client_id, parse_command, state_messages,
)
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store

from .helpers import FakeController, FakeRegistry, make_config


def test_discovery_topics_and_ids():
    cfg = make_config()
    msgs = discovery_messages(cfg)
    topics = [t for t, _, _ in msgs]
    assert len(topics) == len(set(topics))
    assert "homeassistant/sensor/ttywall/ttywall_problems/config" in topics
    assert "homeassistant/switch/ttywall_desk-1/ttywall_desk-1_screen/config" in topics
    assert "homeassistant/select/ttywall_wall_2/ttywall_wall_2_page/config" in topics
    uids = set()
    for t, p, retain in msgs:
        assert retain is True
        d = json.loads(p)
        assert d["unique_id"] not in uids
        uids.add(d["unique_id"])
        assert t.split("/")[-2] == d["unique_id"]
        assert d["origin"]["name"] == "ttywall" and d["origin"]["sw_version"]
        assert d["availability"][0]["topic"] == "ttywall/availability"


def test_display_entities_use_two_availabilities_and_via_device():
    cfg = make_config()
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    scr = by["ttywall_desk-1_screen"]
    assert [a["topic"] for a in scr["availability"]] == ["ttywall/availability", "ttywall/display/desk-1/availability"]
    assert scr["availability_mode"] == "all"
    assert scr["device"]["via_device"] == "ttywall"
    assert scr["device"]["identifiers"] == ["ttywall_desk-1"]
    assert "via_device" not in by["ttywall_problems"]["device"]
    # the connectivity sensor must stay available while the display is away
    assert len(by["ttywall_desk-1_connected"]["availability"]) == 1
    assert by["ttywall_wall_2_page"]["options"] == ["net"]
    assert by["ttywall_desk-1_page"]["options"] == ["main", "net"]
    assert by["ttywall_problem"]["device_class"] == "problem"


def test_custom_instance_and_prefix():
    cfg = make_config(instance="wall", discovery_prefix="ha")
    msgs = discovery_messages(cfg, displays=["desk-1"])
    assert msgs[0][0].startswith("ha/sensor/wall/wall_")
    assert all(json.loads(p)["availability"][0]["topic"] == "wall/availability" for _, p, _ in msgs)
    assert Names.of(cfg).ha_status == "ha/status"


def test_update_available_entity_and_state(world):
    cfg, store, reg = world
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    e = by["ttywall_desk-1_update_available"]
    assert e["device_class"] == "update" and e["value_template"] == "{{ value_json.update_available }}"
    assert e["entity_category"] == "diagnostic" and e["state_topic"] == "ttywall/display/desk-1/state"

    def state():
        return json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])["update_available"]
    assert state() == "OFF"
    reg.add("desk-1", client_update=lambda d: {"outdated": True})
    assert state() == "OFF"   # FakeRegistry.add makes a viewer; the registry method is what counts
    reg.client_update = lambda d: {"outdated": True}
    assert state() == "ON"
    reg.client_update = lambda d: None
    assert state() == "OFF"


def test_ident():
    assert ident("wall.2/x") == "wall_2_x"


@pytest.fixture
def world(clock):
    cfg = make_config()
    store = Store(clock=clock)
    reg = FakeRegistry()
    return cfg, store, reg


def _by_topic(msgs):
    return {t: (p, r) for t, p, r in msgs}


def test_server_state_json(world):
    cfg, store, reg = world
    store.publish("k8s", Snapshot(items=[Item("a", "pod x", Severity.CRIT), Item("b", "pod y", Severity.WARN)]))
    m = _by_topic(state_messages(cfg, store, reg, 15))
    st, retain = m["ttywall/state"]
    assert retain is False
    d = json.loads(st)
    assert d["problems"] == 2 and d["critical"] == 1 and d["warnings"] == 1 and d["problem"] == "ON"
    assert d["top_problem"] == "k8s: pod x"
    assert d["top"][0]["severity"] == "crit" and len(d["top"]) == 2
    assert m["ttywall/mute/state"] == ("OFF", True)
    assert m["ttywall/mute_minutes/state"] == ("15", True)
    assert m["ttywall/flashing/state"] == ("ON", True)
    store.ack_all()
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/state"][0])
    assert d["problems"] == 0 and d["acknowledged"] == 2 and d["problem"] == "OFF" and d["top_problem"] == "none"


def test_clear_state(world):
    cfg, store, reg = world
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/state"][0])
    assert d["problem"] == "OFF" and d["top_problem"] == "none" and d["top"] == []


def test_display_state(world):
    cfg, store, reg = world
    m = _by_topic(state_messages(cfg, store, reg, 15))
    assert m["ttywall/display/desk-1/availability"] == ("offline", True)
    assert json.loads(m["ttywall/display/desk-1/state"][0])["connected"] == "OFF"
    reg.add("desk-1", page="net", rotating=True, status={"screen": "off", "temp_c": 51.5, "throttled": 0x50005})
    m = _by_topic(state_messages(cfg, store, reg, 15))
    assert m["ttywall/display/desk-1/availability"] == ("online", True)
    d = json.loads(m["ttywall/display/desk-1/state"][0])
    assert {k: v for k, v in d.items() if not k.startswith("health_")} == {
        "connected": "ON", "size": "240x67", "temperature": 51.5, "undervoltage": "ON",
        "keyboard_active": "OFF", "screensaver_showing": "OFF", "update_available": "OFF", "client_update": "none", "clock_skew": None,
        "rtt_ms": None, "net_clock": None, "net_gateway": None, "net_dns": None, "net_link": None, "clock_source": None,
        "clock_offset_ms": None, "clock_synced_ago": None}
    assert d["health_cpu_pct"] is None and d["health_wifi_dbm"] is None  # not reported: unknown in Home Assistant
    assert m["ttywall/display/desk-1/screen/state"] == ("OFF", True)
    assert m["ttywall/display/desk-1/page/state"] == ("net", True)
    assert m["ttywall/display/desk-1/rotate/state"] == ("ON", True)
    # page not valid for display falls back to first valid page
    reg.add("wall.2", page="main")
    m = _by_topic(state_messages(cfg, store, reg, 15))
    assert m["ttywall/display/wall.2/page/state"][0] == "net"


def test_stale_sources_attribute(world, clock):
    cfg, store, reg = world
    store.register_source("a", 10)
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/state"][0])
    assert d["stale_sources"] == 0  # startup grace, never reported
    store.publish("b", Snapshot())
    clock.advance(100)
    store.tick()
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/state"][0])
    assert d["stale_names"] == ["b"]


@pytest.mark.parametrize("topic,payload,expect", [
    ("ttywall/display/desk-1/screen/set", "ON", ("screen", "desk-1", True)),
    ("ttywall/display/desk-1/screen/set", "off", ("screen", "desk-1", False)),
    ("ttywall/display/desk-1/page/set", "net", ("page", "desk-1", "net")),
    ("ttywall/display/wall.2/next_page/set", "PRESS", ("next_page", "wall.2", None)),
    ("ttywall/display/wall.2/prev_page/set", "PRESS", ("prev_page", "wall.2", None)),
    ("ttywall/display/desk-1/rotate/set", "ON", ("rotate", "desk-1", True)),
    ("ttywall/display/desk-1/identify/set", "PRESS", ("identify", "desk-1", None)),
    ("ttywall/display/desk-1/reset_radar_view/set", "PRESS", ("reset_radar_view", "desk-1", None)),
    ("ttywall/ack_all/set", "PRESS", ("ack_all", None, None)),
    ("ttywall/mute/set", "ON", ("mute", None, True)),
    ("ttywall/mute_minutes/set", "30", ("mute_minutes", None, 30.0)),
    ("ttywall/flashing/set", "OFF", ("flashing", None, False)),
])
def test_parse_command_ok(topic, payload, expect):
    c = parse_command(make_config(), topic, payload)
    assert (c.name, c.display, c.value) == expect


@pytest.mark.parametrize("topic,payload", [
    ("ttywall/display/desk-1/screen/set", "maybe"),
    ("ttywall/display/desk-1/page/set", "nope"),
    ("ttywall/display/wall.2/page/set", "main"),  # not in that display's pages
    ("ttywall/display/ghost/screen/set", "ON"),
    ("ttywall/display/desk-1/next_page/set", "ON"),
    ("ttywall/mute_minutes/set", "2"),
    ("ttywall/mute_minutes/set", "abc"),
    ("ttywall/mute_minutes/set", "nan"),
    ("ttywall/unknown/set", "ON"),
    ("other/ack_all/set", "PRESS"),
    ("ttywall/display/desk-1/screen", "ON"),
])
def test_parse_command_rejected(topic, payload):
    assert parse_command(make_config(), topic, payload) is None


def test_bridge_dispatch_and_ignore(world, caplog):
    cfg, store, reg = world
    ctl = FakeController()
    b = MqttBridge(cfg, store, reg, ctl)
    assert b.handle_message("ttywall/display/desk-1/screen/set", b"OFF")
    assert b.handle_message("ttywall/display/desk-1/page/set", b"net")
    assert b.handle_message("ttywall/mute_minutes/set", b"45")
    assert b.handle_message("ttywall/mute/set", b"ON")
    assert b.handle_message("ttywall/mute/set", b"OFF")
    assert b.handle_message("ttywall/ack_all/set", b"PRESS")
    with caplog.at_level("WARNING"):
        assert not b.handle_message("ttywall/display/desk-1/screen/set", b"\xff\xfe")
    assert "ignoring" in caplog.text
    assert ctl.calls == [
        ("set_screen", "desk-1", False), ("set_page", "desk-1", "net"), ("mute", 45.0),
        ("unmute",), ("ack_all",),
    ]


def test_bridge_real_controller_mute(world):
    cfg, store, reg = world
    b = MqttBridge(cfg, store, reg)
    b.handle_message("ttywall/mute_minutes/set", b"10")
    b.handle_message("ttywall/mute/set", b"ON")
    assert store.is_muted
    assert store.muted_until - store.clock() == pytest.approx(600)
    b.handle_message("ttywall/flashing/set", b"OFF")
    assert not store.flashing_enabled


def test_client_id_persisted(tmp_path):
    a = load_client_id("ttywall", tmp_path)
    assert a.startswith("ttywall-ttywall-") and len(a) == len("ttywall-ttywall-") + 8
    assert load_client_id("ttywall", tmp_path) == a
    assert load_client_id("ttywall", None) != load_client_id("ttywall", None)
    assert load_client_id("x", tmp_path / "missing" / "deeper").startswith("ttywall-x-")


def test_credentials_resolved_lazily(world, tmp_path, monkeypatch):
    from ttywall.control.mqtt import resolve_credentials
    pw = tmp_path / "pw"
    pw.write_text("s3cret\n")
    user, p = resolve_credentials({"username": "ha", "password_file": str(pw)})
    assert (user, p) == ("ha", "s3cret")
    monkeypatch.setenv("MQ_USER", "u2")
    assert resolve_credentials({"username_env": "MQ_USER"}) == ("u2", None)


# ---- S frame contract: the real Pi client's status() feeds the bridge ----------


def _load_client():
    import importlib.machinery
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "client" / "ttywall-tty"
    loader = importlib.machinery.SourceFileLoader("ttywall_tty_x", str(path))
    spec = importlib.util.spec_from_loader("ttywall_tty_x", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ttywall_tty_x"] = mod
    loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("raw,uv", [("0x50005", "ON"), ("0x50000", "OFF"), ("0x0", "OFF")])
def test_real_client_status_reaches_ha_entities(world, monkeypatch, raw, uv):
    tt = _load_client()
    real_read_throttled = tt.read_throttled
    monkeypatch.setattr(tt, "read_temp", lambda *a, **k: 48.3)
    monkeypatch.setattr(tt, "read_throttled", lambda *a, **k: real_read_throttled(lambda argv: f"throttled={raw}\n"))

    class _Tty:
        def size(self):
            return 240, 67

    s = tt.Settings(server="https://example.com:8443", name="desk-1", state_dir=".dev/none")
    status = json.loads(json.dumps(tt.Client(s, _Tty(), probes=True).status()))  # as on the wire
    cfg, store, reg = world
    reg.add("desk-1", status=status)
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])
    assert d["temperature"] == 48.3
    assert d["undervoltage"] == uv


def test_undervoltage_accepts_legacy_dict():
    from ttywall.control.mqtt import _undervoltage

    assert _undervoltage({"throttled": {"raw": "0x50005", "under_voltage": True}}) is True
    assert _undervoltage({"throttled": {"under_voltage": False}}) is False
    assert _undervoltage({"throttled": "0x1"}) is True
    assert _undervoltage({}) is False


# ---- clean shutdown publishes retained offline ---------------------------------


class _FakeMqttClient:
    instances: list = []

    def __init__(self, **kw):
        self.published: list = []
        _FakeMqttClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def subscribe(self, *a, **k):
        pass

    async def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))

    @property
    def messages(self):
        async def gen():
            await asyncio.Event().wait()
            yield  # pragma: no cover
        return gen()


async def test_cancel_publishes_offline(world, monkeypatch):
    import ttywall.control.mqtt as mq

    _FakeMqttClient.instances.clear()
    monkeypatch.setattr(mq.aiomqtt, "Client", _FakeMqttClient)
    cfg, store, reg = world
    reg.add("desk-1")
    bridge = mq.MqttBridge(cfg, store, reg)
    task = asyncio.create_task(bridge.run())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if _FakeMqttClient.instances and any(t == "ttywall/state" for t, *_ in _FakeMqttClient.instances[0].published):
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    pub = _FakeMqttClient.instances[0].published
    last = {}
    for t, p, q, r in pub:
        last[t] = (p, q, r)
    assert last["ttywall/availability"] == ("offline", 1, True)
    assert last["ttywall/display/desk-1/availability"] == ("offline", 1, True)
    assert last["ttywall/display/wall.2/availability"] == ("offline", 1, True)


# -- applying MQTT setting changes without a restart (issue 87) --

async def test_connection_change_says_offline_then_reconnects_with_new_settings():
    old = make_config()
    new = make_config(host="192.0.2.20", port=1884)
    b = MqttBridge(old, Store(), FakeRegistry(), FakeController())
    sent = []

    class Client:
        async def publish(self, topic, payload, qos=0, retain=False):
            sent.append((topic, payload, retain))

    b._client = Client()
    await b.reconfigure(new)
    # offline for the server and every display, published on the old connection
    assert ("ttywall/availability", "offline", True) in sent
    assert ("ttywall/display/desk-1/availability", "offline", True) in sent
    assert b._reconnect.is_set()
    assert b.config is new
    assert b._client_kwargs()["hostname"] == "192.0.2.20" and b._client_kwargs()["port"] == 1884
    # same instance and prefix: discovery (unique_ids) is not removed
    assert not any(p == b"" for _, p, _ in sent)


async def test_instance_change_removes_old_discovery_and_uses_new_client_id():
    b = MqttBridge(make_config(), Store(), FakeRegistry(), FakeController())
    sent = []

    class Client:
        async def publish(self, topic, payload, qos=0, retain=False):
            sent.append((topic, payload))

    b._client = Client()
    await b.reconfigure(make_config(instance="wall"))
    assert ("homeassistant/sensor/ttywall/ttywall_problems/config", b"") in sent
    assert ("ttywall/availability", "offline") in sent
    assert b.names.instance == "wall"


async def test_unrelated_change_does_not_reconnect():
    b = MqttBridge(make_config(), Store(), FakeRegistry(), FakeController())
    await b.reconfigure(make_config())
    assert not b._reconnect.is_set()


async def test_run_connects_again_after_a_connection_change(monkeypatch):
    b = MqttBridge(make_config(), Store(), FakeRegistry(), FakeController())
    hosts = []

    async def session():
        hosts.append(b.config.mqtt["host"])
        b._reconnect.clear()
        if len(hosts) == 1:
            await b._switch_connection(b.config, make_config(host="192.0.2.30"), None)
            return
        raise asyncio.CancelledError

    monkeypatch.setattr(b, "_session", session)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(b.run(), 5)
    assert hosts == ["192.0.2.10", "192.0.2.30"]


async def test_bridge_idles_without_mqtt_and_starts_when_configured(monkeypatch):
    from ttywall.config import build_config
    cfg = build_config({"pages": {"main": {"boxes": []}}})
    b = MqttBridge(cfg, Store(), FakeRegistry(), FakeController())
    hosts = []

    async def session():
        hosts.append(b.config.mqtt["host"])
        raise asyncio.CancelledError

    monkeypatch.setattr(b, "_session", session)
    t = asyncio.create_task(b.run())
    await asyncio.sleep(0.05)
    assert hosts == [] and not b.connected
    await b.reconfigure(make_config())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t, 5)
    assert hosts == ["192.0.2.10"]


async def test_failed_connect_records_error_and_new_settings_end_the_back_off(monkeypatch):
    import aiomqtt

    import ttywall.control.mqtt as M

    monkeypatch.setattr(M, "BACKOFF_MIN", 30.0)  # a long back-off: only the settings change may end it
    b = MqttBridge(make_config(), Store(), FakeRegistry(), FakeController())
    hosts = []

    async def session():
        b._reconnect.clear()
        hosts.append(b.config.mqtt["host"])
        if len(hosts) == 1:
            raise aiomqtt.MqttError("Connection refused\x1b[2J")
        raise asyncio.CancelledError

    monkeypatch.setattr(b, "_session", session)
    t = asyncio.create_task(b.run())
    await asyncio.sleep(0.05)
    assert b.last_error == "Connection refused [2J"  # printable only
    await b.reconfigure(make_config(host="192.0.2.40"))
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t, 2)
    assert hosts == ["192.0.2.10", "192.0.2.40"]


def test_mqtt_state_text():
    from ttywall.web.pages import mqtt_state_text

    assert mqtt_state_text(None) == "not running"
    assert mqtt_state_text({"configured": False, "connected": False}) == "not configured"
    assert mqtt_state_text({"configured": True, "connected": True, "host": "mqtt.example.net"}) == \
        "connected to mqtt.example.net"
    assert mqtt_state_text({"configured": True, "connected": False, "host": "mqtt.example.net",
                            "last_error": "refused"}) == "not connected to mqtt.example.net (last error: refused)"


def test_net_checks_state_and_discovery(world):
    cfg, store, reg = world
    reg.add("desk-1", status={"net": {"clock": True, "gateway": False, "dns": True, "link": "eth0 up, ethernet 1000 Mb/s"}})
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])
    assert (d["net_clock"], d["net_gateway"], d["net_dns"], d["net_link"]) == ("OFF", "ON", "OFF", "eth0 up, ethernet 1000 Mb/s")
    # offline: unknown, not the last values
    d = json.loads(_by_topic(state_messages(cfg, store, None, 15))["ttywall/display/desk-1/state"][0])
    assert d["net_clock"] is None and d["net_link"] is None
    from ttywall.control.mqtt import _net_checks
    assert _net_checks({"net": {"clock": "yes"}})["net_clock"] is None
    assert _net_checks({})["net_link"] is None
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    for k in ("clock", "gateway", "dns"):
        e = by[f"ttywall_desk-1_net_{k}"]
        assert e["device_class"] == "problem" and e["entity_category"] == "diagnostic"
        assert e["value_template"] == "{{ value_json.net_%s }}" % k and e["payload_on"] == "ON"
    assert by["ttywall_desk-1_net_link"]["value_template"] == "{{ value_json.net_link }}"


def test_clock_skew_entity(world):
    cfg, store, reg = world
    reg.add("desk-1", status={"clock_skew": -12.6})
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])
    assert d["clock_skew"] == -13
    d = json.loads(_by_topic(state_messages(cfg, store, None, 15))["ttywall/display/desk-1/state"][0])
    assert d["clock_skew"] is None
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    e = by["ttywall_desk-1_clock_skew"]
    assert e["unit_of_measurement"] == "s" and e["value_template"] == "{{ value_json.clock_skew }}"


def test_rtt_and_time_service_entities(world):  # #427
    cfg, store, reg = world
    reg.add("desk-1", status={"rtt_ms": 12.4, "net": {"clock_source": "chrony"}})
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])
    assert d["rtt_ms"] == 12 and d["clock_source"] == "chrony"
    d = json.loads(_by_topic(state_messages(cfg, store, None, 15))["ttywall/display/desk-1/state"][0])
    assert d["rtt_ms"] is None and d["clock_source"] is None
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    assert by["ttywall_desk-1_rtt"]["unit_of_measurement"] == "ms"
    assert by["ttywall_desk-1_clock_source"]["value_template"] == "{{ value_json.clock_source }}"
    assert by["ttywall_desk-1_clock_offset"]["unit_of_measurement"] == "ms"
    assert by["ttywall_desk-1_clock_synced_ago"]["unit_of_measurement"] == "s"


def test_screensaver_showing_entity(world):  # #537
    cfg, store, reg = world
    reg.add("desk-1")
    by = {json.loads(p)["unique_id"]: json.loads(p) for _, p, _ in discovery_messages(cfg)}
    e = by["ttywall_desk-1_screensaver_showing"]
    assert e["value_template"] == "{{ value_json.screensaver_showing }}" and e["payload_on"] == "ON"
    assert [a["topic"] for a in e["availability"]] == ["ttywall/availability", "ttywall/display/desk-1/availability"]
    reg.screensaver_showing = lambda d: d == "desk-1"
    d = json.loads(_by_topic(state_messages(cfg, store, reg, 15))["ttywall/display/desk-1/state"][0])
    assert d["screensaver_showing"] == "ON"


def test_update_client_button_parses():
    from ttywall.control.mqtt import parse_command

    cfg = make_config()
    d = next(iter(cfg.displays))
    cmd = parse_command(cfg, f"ttywall/display/{d}/update_client/set", "PRESS")
    assert cmd is not None and cmd.name == "update_client" and cmd.display == d
    assert parse_command(cfg, f"ttywall/display/{d}/update_client/set", "ON") is None


def test_screen_rotation_select_parses_and_reports():
    from ttywall.control.mqtt import parse_command

    cfg = make_config()
    d = next(iter(cfg.displays))
    topic = f"ttywall/display/{d}/console_rotate/set"
    for payload, turns in (("0", 0), ("90", 1), ("180", 2), ("270", 3)):
        cmd = parse_command(cfg, topic, payload)
        assert (cmd.name, cmd.display, cmd.value) == ("console_rotate", d, turns)
    for payload in ("1", "45", "not supported by this device", ""):
        assert parse_command(cfg, topic, payload) is None
