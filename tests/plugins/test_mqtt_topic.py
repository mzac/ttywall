"""mqtt_topic plugin against a fake MQTT broker (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.mqtt import FakeMqtt
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _mqtt
from ttywall.plugins.base import inherit_server_mqtt, validate_options
from ttywall.plugins.mqtt_topic import MqttTopicPlugin, parse_rule, read_payload

NOW = 1_800_000_000.0


@pytest.fixture
async def broker():
    b = FakeMqtt()
    await b.start()
    yield b
    await b.stop()


def mk(b: FakeMqtt, *topics: str, password: str | None = None, **config):
    cfg = {"host": b.host, "port": b.port, "timeout": 2, "topics": list(topics), **config}
    h = Harness(MqttTopicPlugin(), cfg, {"password": password} if password else {}, interval=2.0)
    return h


def by_key(snap):
    return {i.key: i for i in snap.items}


async def started(b, *topics, **kw):
    h = mk(b, *topics, **kw)
    h.start()
    return h


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(MqttTopicPlugin.config_schema)
    validate_options(MqttTopicPlugin, {"id": "m", "type": "mqtt_topic", "topics": ["home/+/temp path=value"], "password_env": "X"})
    validate_options(MqttTopicPlugin, {"id": "m", "type": "mqtt_topic", "topics": ["a"], "host": "mqtt.example.net", "tls": True})
    for bad in ({"id": "m", "type": "mqtt_topic"}, {"id": "m", "type": "mqtt_topic", "topics": []},
                {"id": "m", "type": "mqtt_topic", "topics": ["a"], "password": "clear"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(MqttTopicPlugin, bad)


def test_rule_parsing_and_malformed_lines():
    r = parse_rule('home/+/temp title="Room temp" path=a.b[0] unit=C warn=26 crit=30 dir=above stale=60 map=offline:crit,*:ok', 1)
    assert r["filter"] == "home/+/temp" and r["warn"] == 26 and r["map"] == {"offline": "crit", "*": "ok"}
    for bad in ("", "a/#/b", "a/b+", "a nokey", "a regex=(", "a map=x", "a map=x:boom", "a warn=x", "a path=..", "a stale=0",
                "a decimals=9", 'a title="x'):
        with pytest.raises(ValueError):
            parse_rule(bad, 1)


def test_filter_matching():
    m = _mqtt.topic_matches
    assert m("a/+/c", "a/b/c") and not m("a/+/c", "a/b/d") and m("a/#", "a/b/c") and m("a/#", "a")
    assert not m("#", "$SYS/x") and m("$SYS/#", "$SYS/x") and not m("a/b", "a/b/c")


def test_read_payload_paths_regex_and_malformed():
    assert read_payload({"path": "a.b[1]"}, '{"a": {"b": [1, 2.5]}}') == ("2.5", 2.5, "")
    assert read_payload({"path": "x"}, '{"a": 1}')[2] == "path not found in the payload"
    assert read_payload({"path": "x"}, "not json")[2] == "payload is not JSON"
    assert read_payload({"regex": r"temp=([\d.]+)C"}, "temp=21.5C") == ("21.5", 21.5, "")
    assert read_payload({"regex": r"\d+"}, "none")[2] == "regex did not match"
    assert read_payload({"path": "s"}, '{"s": true}')[0] == "true"
    assert read_payload({}, "nan")[1] is None


async def test_healthy_values_and_thresholds(broker):
    await broker.publish("home/kitchen/temp", '{"value": 21.5}', retain=True)    # retained: the start value
    await broker.publish("home/attic/temp", '{"value": 28}', retain=True)
    await broker.publish("home/cellar/temp", '{"value": 35}', retain=True)
    h = await started(broker, "home/+/temp path=value unit=C warn=26 crit=30 title=Temp")
    try:
        await h.until(lambda: h.snaps and len(h.last.items) == 3)
        items = by_key(h.last)
        assert items["topic/home/kitchen/temp"].severity is Severity.OK
        assert items["topic/home/kitchen/temp"].title == "Temp kitchen/temp"
        assert items["topic/home/attic/temp"].severity is Severity.WARN
        assert items["topic/home/cellar/temp"].severity is Severity.CRIT
        assert "35 C" in items["topic/home/cellar/temp"].detail
        # a new reading appears and a problem clears
        await broker.publish("home/cellar/temp", '{"value": 20}')
        await h.until(lambda: by_key(h.last)["topic/home/cellar/temp"].severity is Severity.OK)
        assert broker.violations == []
        assert set(broker.packets) <= {1, 8, 12, 14}      # never a PUBLISH
    finally:
        await h.stop()


async def test_value_table_and_empty_clears(broker):
    h = await started(broker, "dev/+/state map=online:ok,offline:crit,*:warn")
    try:
        await h.until(lambda: h.snaps and broker.subs)
        await broker.publish("dev/a/state", "Online")
        await broker.publish("dev/b/state", "offline")
        await broker.publish("dev/c/state", "weird")
        await h.until(lambda: len(h.last.items) == 3)
        sev = {k: i.severity for k, i in by_key(h.last).items()}
        assert sev == {"topic/dev/a/state": Severity.OK, "topic/dev/b/state": Severity.CRIT, "topic/dev/c/state": Severity.WARN}
        await broker.publish("dev/b/state", "", retain=True)       # an empty retained message clears the topic
        await h.until(lambda: len(h.last.items) == 2)
    finally:
        await h.stop()


async def test_malformed_payload_is_unknown_and_stale_after_n_seconds(broker):
    h = await started(broker, "s/json path=v", "s/old stale=2")
    try:
        await h.until(lambda: h.snaps and broker.subs)
        await broker.publish("s/json", "not json")
        await broker.publish("s/old", "5")
        await h.until(lambda: len(h.last.items) == 2)
        assert by_key(h.last)["topic/s/json"].severity is Severity.UNKNOWN
        await h.until(lambda: by_key(h.last)["topic/s/old"].severity is Severity.UNKNOWN, timeout=12)
        assert "no message for" in by_key(h.last)["topic/s/old"].detail
        await broker.publish("s/old", "6")               # a message clears it
        await h.until(lambda: by_key(h.last)["topic/s/old"].severity is Severity.OK, timeout=10)
    finally:
        await h.stop()


async def test_fixed_topic_that_never_speaks_goes_stale(broker):
    h = await started(broker, "never/seen stale=1")
    try:
        await h.until(lambda: h.snaps and h.last.items, timeout=12)
        assert h.last.items[0].severity is Severity.UNKNOWN
    finally:
        await h.stop()


async def test_wrong_credentials_is_auth_failed():
    b = FakeMqtt(user="mon")
    await b.start()
    h = mk(b, "a/b", username="mon", password="wrong")
    try:
        with pytest.raises(AuthError):
            await h.plugin.run(h.ctx)
        ok = mk(b, "a/b", username="mon", password=b.password)
        assert "connected to" in await ok.plugin.test(ok.ctx)
        assert b.logins[-1] == ("mon", b.password)
        await ok.sessions.close()
    finally:
        await h.sessions.close()
        await b.stop()


async def test_unreachable_and_refused_subscriptions():
    h = Harness(MqttTopicPlugin(), {"host": "127.0.0.1", "port": 1, "timeout": 0.5, "topics": ["a"]})
    try:
        with pytest.raises(ConnectionError):
            await h.plugin.run(h.ctx)
    finally:
        await h.sessions.close()
    b = FakeMqtt(deny=("a/b",))
    await b.start()
    h = mk(b, "a/b")
    try:
        with pytest.raises(ConnectionError, match="refused every subscription"):
            await h.plugin.run(h.ctx)
    finally:
        await h.sessions.close()
        await b.stop()


async def test_broker_going_away_raises_so_the_runtime_restarts_us(broker):
    h = await started(broker, "a/b")
    try:
        await h.until(lambda: h.snaps and broker.subs)
        await broker.stop()
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(h.task, 5)
    finally:
        await h.sessions.close()


async def test_malformed_packet_from_the_broker(broker):
    broker.garbage = True
    h = mk(broker, "a/b")
    try:
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    finally:
        await h.sessions.close()


async def test_oversized_message_is_dropped_not_fatal(broker):
    h = await started(broker, "big/#")
    try:
        await h.until(lambda: h.snaps and broker.subs)
        await broker.publish("big/x", b"x" * (_mqtt.MAX_PACKET + 10))
        await broker.publish("big/y", "7")
        await h.until(lambda: "topic/big/y" in by_key(h.last))
        assert "topic/big/x" not in by_key(h.last) and h.last.facts["dropped"] == 1
    finally:
        await h.stop()


async def test_test_method_lists_what_arrives(broker):
    await broker.publish("t/1", "1", retain=True)
    h = mk(broker, "t/#")
    try:
        assert "1 topic sent a message" in await h.plugin.test(h.ctx)
        assert broker.violations == []
    finally:
        await h.sessions.close()


async def test_secret_leak_marker_never_in_logs_or_snapshots(broker, caplog):
    secret = "synthetic-marker-secret-9f3"
    b = FakeMqtt(user="mon", password=secret)
    await b.start()
    await b.publish("a/b", "1", retain=True)
    caplog.set_level(logging.DEBUG)
    h = mk(b, "a/b", username="mon", password=secret)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert secret not in json.dumps([[i.detail, i.title] for i in h.last.items]) + json.dumps(h.last.facts, default=str)
        assert secret not in caplog.text
    finally:
        await h.stop()
        await b.stop()


def test_server_broker_is_the_default():
    mqtt = {"host": "mqtt.example.net", "port": 1883, "username": "ttywall"}
    lookup = lambda cfg, name: "server-pw" if name == "password" else None  # noqa: E731
    raw, look = inherit_server_mqtt(MqttTopicPlugin, {"id": "m", "topics": ["a"]}, None, (mqtt, lookup))
    assert raw["host"] == "mqtt.example.net" and raw["port"] == 1883 and raw["username"] == "ttywall"
    assert look(raw, "password") == "server-pw"
    own, look = inherit_server_mqtt(MqttTopicPlugin, {"host": "other.example.net", "topics": ["a"]}, None, (mqtt, lookup))
    assert own["host"] == "other.example.net" and "username" not in own and look is None
    same, _ = inherit_server_mqtt(MqttTopicPlugin, {"topics": ["a"]}, None, None)
    assert "host" not in same                       # no MQTT configured: the source reports "no broker"
    # an instance with its own user name (in any form) never gets the server's password
    for key in ("username", "username_file", "username_env"):
        _raw, look = inherit_server_mqtt(MqttTopicPlugin, {"topics": ["a"], key: "x"}, None, (mqtt, lookup))
        assert look({}, "password") is None


def test_mapped_reason_is_cleaned():
    from ttywall.plugins.mqtt_topic import judge
    sev, why = judge({"map": {"*": "warn"}}, "bad\x1b[2Jvalue", None)
    assert sev is Severity.WARN and "\x1b" not in why


def _facts_view(state=SourceState.FRESH, age=0.0):
    rows = [
        {"name": "Cellar temp", "topic": "home/cellar/temp", "value": "35", "unit": "C", "number": 35.0, "state": "crit",
         "severity": "crit", "why": "above 30", "ts": NOW - 5, "retained": False, "history": [20, 25, 30, 33, 35]},
        {"name": "Door", "topic": "home/door", "value": "offline", "unit": "", "number": None, "state": "warn",
         "severity": "warn", "why": "is offline", "ts": NOW - 400, "retained": False, "history": []},
        {"name": "Kitchen temp", "topic": "home/kitchen/temp", "value": "21.5", "unit": "C", "number": 21.5,
         "state": "ok", "severity": "ok", "why": "", "ts": NOW - 30, "retained": True, "history": [21, 21.5, 21.4, 21.5, 21.5]},
        {"name": "Garage", "topic": "home/garage", "value": "3", "unit": "", "number": 3.0, "state": "stale",
         "severity": "unknown", "why": "no message for 2h", "ts": NOW - 7200, "retained": False, "history": []},
    ]
    from ttywall.core.state import Snapshot
    return view_of(Snapshot(items=(), facts={"topics": rows, "total": 4}), now=NOW, state=state, age=age)


def test_widget_golden_frames():
    view = _facts_view()
    for name in ("list", "tile", "big"):
        check_golden(f"mqtt_topic_{name}", MqttTopicPlugin.widgets[name]({}), view)
    from ttywall.core.state import Snapshot

    # the weather panels from mapped topics (option ``weather``)
    weather = view_of(Snapshot(facts={"temperature": 12.5, "dew_point": 8.0, "humidity": 70, "pressure": 1013.0,
                                      "wind": 4.0, "wind_dir": 250, "temp_unit": "C", "pressure_unit": "hPa",
                                      "wind_unit": "m/s", "observed_ts": int(NOW)}), now=NOW)
    check_golden("mqtt_topic_station_plot", MqttTopicPlugin.widgets["station_plot"]({}), weather)
    check_golden("mqtt_topic_metar_line", MqttTopicPlugin.widgets["metar_line"]({}), weather)
    check_golden("mqtt_topic_wind_components", MqttTopicPlugin.widgets["wind_components"]({"axis": 90}), weather)


def test_widgets_survive_tiny_empty_and_stale_views():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    for view in (view_of(Snapshot()), view_of(Snapshot(facts={"topics": []})), _facts_view(SourceState.STALE, 300), _facts_view()):
        for w in MqttTopicPlugin.widgets.values():
            for opts in ({}, {"topic": "Door"}, {"topic": "nope"}):
                for size in ((1, 1), (5, 2), (40, 8)):
                    render(w(opts), view, *size, LINUX)


async def test_scheduler_gives_a_source_without_host_the_server_broker(broker):
    from tests.plugins.s2_helpers import Clock, wait_state
    from ttywall.config import PluginConfig
    from ttywall.core.httpclient import HttpSessions
    from ttywall.core.rules import RuleSet
    from ttywall.core.scheduler import Scheduler
    from ttywall.core.state import Store
    from ttywall.plugins.base import load_registry

    await broker.publish("srv/x", "5", retain=True)
    clock = Clock()
    store = Store(clock=clock)
    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, clock=clock)
    sched.server_mqtt = lambda: ({"host": broker.host, "port": broker.port}, None)
    cfg = {"id": "m1", "type": "mqtt_topic", "topics": ["srv/#"]}      # no host: the server's broker
    sched.start([PluginConfig("m1", "mqtt_topic", cfg)])
    try:
        await wait_state(store, "m1", SourceState.FRESH)
        assert [i.key for i in store.view("m1").items] == ["topic/srv/x"]
        assert broker.violations == []
        assert await sched.restart_server_mqtt_users() == ["m1"]
    finally:
        await sched.stop()
        await sessions.close()


async def test_qos1_subscription_is_acknowledged_and_still_read_only(broker):
    await broker.publish("q/a", "1", retain=True)
    h = mk(broker, "q/#", qos=1)
    h.start()
    try:
        await h.until(lambda: h.snaps and "topic/q/a" in by_key(h.last))
        await broker.publish("q/b", "2")
        await h.until(lambda: "topic/q/b" in by_key(h.last))
        assert set(broker.requested) == {1}
        assert broker.packets.count(4) == 2          # one PUBACK per QoS 1 delivery
        assert broker.acked == broker.sent_pids
        assert broker.violations == [] and 3 not in broker.packets
    finally:
        await h.stop()


async def test_default_is_qos0(broker):
    h = mk(broker, "q/#")
    h.start()
    try:
        await h.until(lambda: bool(h.snaps))
        assert set(broker.requested) == {0} and 4 not in broker.packets
    finally:
        await h.stop()


def test_qos_option_is_validated():
    with pytest.raises(ValueError):
        _mqtt.Subscriber("h", 1, client_id="x", qos=2)
    base = {"id": "m", "type": "mqtt_topic", "topics": ["a/b"]}
    validate_options(MqttTopicPlugin, {**base, "qos": 1})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(MqttTopicPlugin, {**base, "qos": 2})


async def test_qos1_oversized_message_is_still_acknowledged(broker):
    # an un-acked QoS 1 message would sit in the broker's in-flight window for the whole connection
    h = await started(broker, "big/#", qos=1)
    try:
        await h.until(lambda: h.snaps and broker.subs)
        await broker.publish("big/x", b"x" * (_mqtt.MAX_PACKET + 10))
        await broker.publish("big/y", "7")
        await h.until(lambda: "topic/big/y" in by_key(h.last))
        assert h.last.facts["dropped"] == 1 and "topic/big/x" not in by_key(h.last)
        assert broker.acked == broker.sent_pids and len(broker.acked) == 2
        assert broker.violations == []
    finally:
        await h.stop()


async def test_weather_only_source_publishes_contract_facts(broker):
    await broker.publish("station/out", '{"t": 12.5, "h": 70}', retain=True)
    h = await started(broker, weather=["temperature station/out path=t unit=C", "humidity station/out path=h"])
    try:
        await h.until(lambda: h.snaps and h.last.facts.get("temperature") is not None)
        snap = h.last
    finally:
        await h.stop()
    assert snap.facts["temperature"] == 12.5 and snap.facts["temp_unit"] == "C" and snap.facts["humidity"] == 70
    assert not snap.items and snap.facts["topics"] == []
