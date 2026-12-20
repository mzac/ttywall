"""self plugin: collector table, summary, items, redaction."""

from __future__ import annotations

import asyncio
import time

import jsonschema
import pytest

from tests.plugins.harness import check_golden, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins import self_health as S
from ttywall.plugins.base import validate_options

NOW = 1_800_000_000.0


def data():
    return {
        "sources": [
            {"id": "self", "type": "self", "state": "fresh", "last_ok": NOW - 2, "last_error": None, "interval": 10, "duration": 0.001},
            {"id": "nas", "type": "glances", "state": "fresh", "last_ok": NOW - 12, "last_error": None, "interval": 30, "duration": 0.42},
            {"id": "router", "type": "unifi", "state": "failed", "last_ok": NOW - 900, "interval": 60, "duration": None,
             "last_error": "ClientError: cannot reach https://user:hunter2@router.example.net/api?token=abc123&x=1"},
            {"id": "ups", "type": "nut", "state": "stale", "last_ok": NOW - 400, "last_error": None, "interval": 30, "duration": 2.5},
        ],
        "viewers": 2, "started": NOW - 3 * 86400, "version": "1.2.3",
        "mqtt": {"configured": True, "connected": False, "last_error": "connection refused"},
    }


def snap(cfg=None):
    return S.build_snapshot(data(), cfg or {}, NOW, "self")


def test_schema():
    jsonschema.Draft202012Validator.check_schema(S.SelfPlugin.config_schema)
    validate_options(S.SelfPlugin, {"id": "s", "type": "self", "slow_after": 5})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(S.SelfPlugin, {"id": "s", "type": "self", "bogus": 1})


def test_items_and_facts():
    s = snap()
    items = {i.key: i for i in s.items}
    assert set(items) == {"nas", "router", "ups", "viewers", "mqtt"}  # not itself
    assert items["router"].severity is Severity.OK  # its own unknown problem already exists
    assert items["mqtt"].severity is Severity.WARN and "connection refused" in items["mqtt"].detail
    assert items["viewers"].detail == "2 attached"
    f = s.facts
    assert (f["count"], f["fresh"], f["stale"], f["failed"], f["mqtt"]) == (3, 1, 1, 1, "down")
    assert f["uptime"] == 3 * 86400


def test_error_is_redacted():
    blob = repr(snap())
    for secret in ("hunter2", "abc123"):
        assert secret not in blob
    assert S.clean_error("x" * 500).endswith("…") and len(S.clean_error("x" * 500)) == S.MAX_ERROR


def test_slow_poll_warns():
    items = {i.key: i for i in snap({"slow_after": 0.4}).items}
    assert items["nas"].severity is Severity.WARN and items["ups"].severity is Severity.OK  # stale is not "slow"


def test_mqtt_off_makes_no_item():
    d = data()
    d["mqtt"] = {"configured": False}
    assert "mqtt" not in {i.key for i in S.build_snapshot(d, {}, NOW, "self").items}


async def test_poll_without_provider():
    from tests.plugins.harness import Harness
    S.set_provider(None)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 0
        S.set_provider(data)
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 4  # the harness id is not "self"
    finally:
        S.set_provider(None)
        await h.sessions.close()


def test_golden():
    v = view_of(snap(), NOW)
    check_golden("self_collectors", S.CollectorsWidget(), v)
    check_golden("self_summary", S.SummaryWidget(), v)
    check_golden("self_problems", S.ProblemsWidget(), v)
    check_golden("self_empty", S.CollectorsWidget(), view_of(S.build_snapshot({}, {}, NOW), NOW))


async def test_scheduler_collector_rows():
    import asyncio
    from ttywall.config import PluginConfig
    from ttywall.core.scheduler import Scheduler
    from ttywall.core.state import Store
    from ttywall.plugins.base import PluginRegistry

    store = Store()
    from ttywall.core.rules import RuleSet
    from ttywall.plugins.clock import ClockPlugin

    reg = PluginRegistry()
    reg.register(ClockPlugin)
    sched = Scheduler(store, reg, RuleSet([]))
    sched.start([PluginConfig(id="c1", type="clock", raw={"id": "c1", "type": "clock"})])
    await asyncio.sleep(0.2)
    try:
        rows = sched.collector_rows()
        assert [r["id"] for r in rows] == ["c1"] and rows[0]["type"] == "clock" and rows[0]["state"] == "fresh"
        assert "raw" not in rows[0]
    finally:
        await sched.stop()


def test_mqtt_alert_off_keeps_item_ok():
    sev = {i.key: i.severity for i in S.build_snapshot(data(), {"mqtt_alert": False}, NOW, "self").items}
    assert sev["mqtt"] == Severity.OK
    sev = {i.key: i.severity for i in snap().items}
    assert sev["mqtt"] == Severity.WARN


def test_builtin_self_instance():
    from ttywall.config import build_config, plugins_with_builtin

    def ids(doc):
        return {(p.id, p.type): p.raw for p in plugins_with_builtin(build_config(doc))}

    cfg = build_config({})
    assert cfg.plugins == [] and cfg.raw == {}  # exports and the settings never contain it
    assert ids({})[("self", "self")]["mqtt_alert"] is False
    assert ("self", "self") not in ids({"general": {"self_source": False}})
    mine = ids({"plugins": [{"id": "health", "type": "self"}]})
    assert ("health", "self") in mine and ("self", "self") not in mine
    assert list(ids({"plugins": [{"id": "self", "type": "clock"}]})) == [("self", "clock")]
    # a page may use it without a configured instance
    build_config({"pages": {"p": {"boxes": [{"widget": "self.collectors", "at": [0, 0, 12, 6]}]}}})


# ---- broker state ($SYS topics) --------------------------------------------------------------------------------

SYS = {"$SYS/broker/version": b"mosquitto version 2.0.18", "$SYS/broker/uptime": b"93784 seconds",
       "$SYS/broker/clients/connected": b"7", "$SYS/broker/load/messages/received/1min": b"120.5",
       "$SYS/broker/load/messages/sent/1min": b"60.0"}


def test_read_sys():
    out = S.read_sys(SYS)
    assert out == {"clients": 7, "uptime": 93784.0, "rate": 3.01, "version": "mosquitto version 2.0.18"}
    assert S.read_sys({"$SYS/broker/clients/active": b"3"}) == {"clients": 3}
    assert S.read_sys({"$SYS/broker/uptime": b"soon"}) == {}


def test_broker_items_and_facts():
    d = data()
    d["broker"] = {"reachable": True, "sys": S.read_sys(SYS), "host": "mqtt.example.net:1883"}
    s = S.build_snapshot(d, {}, NOW, "self")
    it = {i.key: i for i in s.items}["broker"]
    assert it.severity is Severity.OK and "7 clients" in it.detail and "3.01 msg/s" in it.detail
    assert s.facts["broker"] == "up" and s.facts["broker_clients"] == 7
    d["broker"] = {"reachable": False, "error": "ConnectionRefusedError: refused", "sys": {}}
    s = S.build_snapshot(d, {}, NOW, "self")
    assert {i.key: i for i in s.items}["broker"].severity is Severity.WARN and s.facts["broker"] == "down"
    assert "broker" not in S.build_snapshot(data(), {}, NOW, "self").facts      # off by default


def test_broker_golden():
    d = data()
    d["broker"] = {"reachable": True, "sys": S.read_sys(SYS)}
    check_golden("self_summary_broker", S.SummaryWidget(), view_of(S.build_snapshot(d, {}, NOW, "self"), NOW))
    d["broker"] = {"reachable": False, "error": "refused"}
    check_golden("self_summary_broker_down", S.SummaryWidget(), view_of(S.build_snapshot(d, {}, NOW, "self"), NOW))


def test_sys_schema():
    validate_options(S.SelfPlugin, {"id": "s", "type": "self", "sys_topics": True, "host": "mqtt.example.net",
                                    "username": "ttywall", "password_env": "X"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(S.SelfPlugin, {"id": "s", "type": "self", "password": "clear"})


async def _poll(cfg, broker, secrets=None):
    from tests.plugins.harness import Harness
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, **cfg}, secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()


async def test_poll_reads_sys_read_only():
    from tests.plugins.fakes.mqtt import FakeMqtt
    b = FakeMqtt(user="ttywall")
    b.retained.update(SYS)
    await b.start()
    try:
        snap_ = await _poll({"host": b.host, "port": b.port, "username": "ttywall"}, b, {"password": b.password})
    finally:
        await b.stop()
    assert snap_.facts["broker"] == "up" and snap_.facts["broker_clients"] == 7
    assert b.violations == [] and 3 not in b.packets            # never a PUBLISH
    assert b.logins == [("ttywall", b.password)]


async def test_poll_unreachable_broker_warns():
    from tests.plugins.fakes.mqtt import FakeMqtt
    b = FakeMqtt()
    await b.start()
    port = b.port
    await b.stop()
    s = await _poll({"host": "127.0.0.1", "port": port}, b)
    assert {i.key: i for i in s.items}["broker"].severity is Severity.WARN and s.facts["broker"] == "down"
    assert s.facts["count"] == 4                                  # the rest of the snapshot is intact


async def test_poll_login_refused_and_sys_denied():
    from tests.plugins.fakes.mqtt import FakeMqtt
    b = FakeMqtt(user="ttywall")
    await b.start()
    try:
        # a refused login is no AuthError (the source would go auth_failed and lose its own state): a warn item
        s = await _poll({"host": b.host, "port": b.port, "username": "other"}, b, {"password": "x"})
        assert s.facts["broker"] == "down" and "login" in {i.key: i for i in s.items}["broker"].detail
    finally:
        await b.stop()
    b = FakeMqtt(deny=tuple(S.SYS_FILTERS))
    await b.start()
    try:
        s = await _poll({"host": b.host, "port": b.port}, b)
    finally:
        await b.stop()
    it = {i.key: i for i in s.items}["broker"]
    assert it.severity is Severity.OK and "not readable" in it.detail


async def test_poll_no_broker_named_warns():
    s = await _poll({}, None)
    assert s.facts["broker"] == "down" and "no broker" in {i.key: i for i in s.items}["broker"].detail


def test_inherits_server_broker():
    from ttywall.plugins.base import inherit_server_mqtt
    raw, _ = inherit_server_mqtt(S.SelfPlugin, {"id": "s", "sys_topics": True}, None,
                                 ({"host": "mqtt.example.net", "port": 1883}, None))
    assert raw["host"] == "mqtt.example.net"


async def test_broker_password_not_leaked(caplog):
    from tests.plugins.fakes.mqtt import FakeMqtt
    b = FakeMqtt(user="ttywall", password="synthetic-leak-marker-0042")
    await b.start()
    try:
        with caplog.at_level("DEBUG"):
            s = await _poll({"host": b.host, "port": b.port, "username": "wrong"}, b, {"password": b.password})
    finally:
        await b.stop()
    assert b.password not in caplog.text and b.password not in repr(s)


async def _until(pred, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "timed out"
        await asyncio.sleep(0.02)


async def test_one_connection_over_several_polls():
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    b = FakeMqtt()
    b.retained.update(SYS)
    await b.start()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port})
    try:
        for _ in range(3):
            snap_ = await h.plugin.poll(h.ctx)
            assert snap_.facts["broker"] == "up" and snap_.facts["broker_clients"] == 7
        assert b.packets.count(1) == 1                          # CONNECT once
        await b.publish("$SYS/broker/clients/connected", b"9")   # a later value shows without a new connection
        await _until(lambda: b"9" in h.plugin._watch_state.msgs.values())
        assert (await h.plugin.poll(h.ctx)).facts["broker_clients"] == 9
        assert b.packets.count(1) == 1 and b.violations == [] and 3 not in b.packets
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()
        await b.stop()
    assert h.plugin._watch_task is None


async def test_reconnects_after_loss(monkeypatch):
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    b = FakeMqtt()
    b.retained.update(SYS)
    await b.start()
    port = b.port
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": port})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["broker"] == "up"
        for w, _ in list(b.subs):
            w.close()                                           # the broker drops the client
        await _until(lambda: not h.plugin._watch_state.connected)
        s = await h.plugin.poll(h.ctx)                          # no waiting: warn at once
        assert s.facts["broker"] == "down" and {i.key: i for i in s.items}["broker"].severity is Severity.WARN
        await _until(lambda: h.plugin._watch_state.connected, 8)   # back-off 1 s, then connected again
        assert (await h.plugin.poll(h.ctx)).facts["broker"] == "up"
        assert b.packets.count(1) == 2
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()
        await b.stop()


async def test_stale_values_warn(monkeypatch):
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    monkeypatch.setattr(S, "SYS_STALE", 0.2)
    b = FakeMqtt()
    b.retained.update(SYS)
    await b.start()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["broker"] == "up"
        await asyncio.sleep(0.4)                                # connected, but nothing new
        s = await h.plugin.poll(h.ctx)
        it = {i.key: i for i in s.items}["broker"]
        assert it.severity is Severity.WARN and "no $SYS update" in it.detail
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()
        await b.stop()


async def test_dead_broker_does_not_hold_later_polls():
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    b = FakeMqtt()
    await b.start()
    port = b.port
    await b.stop()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": "127.0.0.1", "port": port})
    try:
        await h.plugin.poll(h.ctx)
        t0 = time.monotonic()
        s = await h.plugin.poll(h.ctx)
        assert time.monotonic() - t0 < 0.2 and s.facts["broker"] == "down"
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()


async def test_run_stops_the_subscription():
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    b = FakeMqtt()
    b.retained.update(SYS)
    await b.start()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port})
    try:
        h.start()
        await h.until(lambda: h.snaps)
        task = h.plugin._watch_task
        await h.stop()
        assert h.plugin._watch_task is None and task.done()
    finally:
        S.set_provider(None)
        await h.sessions.close()
        await b.stop()


@pytest.mark.parametrize("deny", [False, True])
async def test_silent_broker_goes_stale_unless_sys_refused(monkeypatch, deny):
    """Connected, but no $SYS message ever: warn after SYS_STALE; with every $SYS filter refused it stays ok."""
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    monkeypatch.setattr(S, "SYS_STALE", 0.2)
    b = FakeMqtt(deny=tuple(S.SYS_FILTERS) if deny else ())
    await b.start()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port})
    try:
        await h.plugin.poll(h.ctx)
        await asyncio.sleep(0.4)
        it = {i.key: i for i in (await h.plugin.poll(h.ctx)).items}["broker"]
        if deny:
            assert it.severity is Severity.OK and "not readable" in it.detail
        else:
            assert it.severity is Severity.WARN and "no $SYS update" in it.detail
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()
        await b.stop()


# ---- other brokers' $SYS layouts ---------------------------------------------------------------------------------

EMQX = {"$SYS/brokers/emqx@node1.example.net/version": b"5.8.0",
        "$SYS/brokers/emqx@node1.example.net/uptime": b"1 days, 2 hours, 3 minutes, 4 seconds",
        "$SYS/brokers/emqx@node1.example.net/stats/connections/count": b"12",
        "$SYS/brokers/emqx@node2.example.net/stats/connections/count": b"3",
        "$SYS/brokers/emqx@node2.example.net/uptime": b"300000"}       # EMQX 5: milliseconds


def test_read_sys_emqx_cluster():
    out = S.read_sys(EMQX)
    assert out["clients"] == 15 and out["uptime"] == 300.0 and out["version"] == "5.8.0" and "rate" not in out
    assert S._complete(EMQX)                       # a counter-based rate is not waited for
    assert not S._complete({k: v for k, v in EMQX.items() if not k.endswith("/version")})


def test_read_sys_emqx_uptime_forms_and_partial():
    assert S.read_sys({"$SYS/brokers/x/uptime": b"1 days, 0 hours, 0 minutes, 1 seconds"}) == {"uptime": 86401.0}
    assert S.read_sys({"$SYS/brokers/x/uptime": b"86401000"}) == {"uptime": 86401.0}
    assert S.read_sys({"$SYS/broker/uptime": b"86401"}) == {"uptime": 86401.0}      # Mosquitto: seconds
    # NanoMQ's client events are not read (not subscribed, and no layout maps them)
    assert S.read_sys({"$SYS/brokers/connected": b'{"client_id": "x"}'}) == {}


def test_counter_rates():
    h = {"$SYS/brokers/n1/metrics/messages/received": [(0.0, 100.0), (10.0, 200.0)],
         "$SYS/brokers/n1/metrics/messages/sent": [(0.0, 0.0), (2.0, 50.0)],      # too short a span
         "$SYS/brokers/n1/metrics/messages/other": [(0.0, 1.0), (10.0, 99.0)]}
    r = S._counter_rates(h)
    assert r == {"$SYS/brokers/n1/metrics/messages/received": 10.0, "$SYS/brokers/n1/metrics/messages/other": 9.8}
    assert S.read_sys(EMQX, r)["rate"] == 10.0                                     # only the known counters count


async def test_poll_emqx_layout_and_derived_rate():
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    b = FakeMqtt()
    b.retained.update(EMQX)
    await b.start()
    S.set_provider(data)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port})
    topic = "$SYS/brokers/emqx@node1.example.net/metrics/messages/received"
    try:
        s = await h.plugin.poll(h.ctx)
        assert s.facts["broker"] == "up" and s.facts["broker_clients"] == 15 and s.facts["broker_version"] == "5.8.0"
        await b.publish(topic, b"100")
        await asyncio.sleep(0.1)
        st = h.plugin._watch_state
        st.hist[topic][0] = (st.hist[topic][0][0] - 10, 0.0)                         # as if 10 s ago
        await b.publish(topic, b"200")
        await asyncio.sleep(0.1)
        s = await h.plugin.poll(h.ctx)
        assert 5 < s.facts["broker_rate"] < 40
        assert b.violations == []
    finally:
        S.set_provider(None)
        await h.plugin.close()
        await h.sessions.close()
        await b.stop()


async def test_sys_stale_option(monkeypatch):
    from tests.plugins.fakes.mqtt import FakeMqtt
    from tests.plugins.harness import Harness
    monkeypatch.setattr(S, "SYS_STALE", 0.1)
    b = FakeMqtt()
    b.retained.update(SYS)
    await b.start()
    S.set_provider(data)
    try:
        for stale, want in ((0.2, Severity.WARN), (0, Severity.OK), (3600, Severity.OK)):
            h = Harness(S.SelfPlugin(now=lambda: NOW), {"sys_topics": True, "host": b.host, "port": b.port, "sys_stale": stale})
            try:
                await h.plugin.poll(h.ctx)
                await asyncio.sleep(0.4)
                it = {i.key: i for i in (await h.plugin.poll(h.ctx)).items}["broker"]
                assert it.severity is want, stale
            finally:
                await h.plugin.close()
                await h.sessions.close()
    finally:
        S.set_provider(None)
        await b.stop()


def test_sys_stale_schema():
    validate_options(S.SelfPlugin, {"id": "s", "type": "self", "sys_topics": True, "sys_stale": 300})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(S.SelfPlugin, {"id": "s", "type": "self", "sys_stale": -1})
