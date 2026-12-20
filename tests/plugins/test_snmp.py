"""snmp plugin against a fake UDP agent with a synthetic MIB (no real device is ever contacted)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.snmp import FakeSnmp
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _snmp as S
from ttywall.plugins.base import validate_options
from ttywall.plugins.snmp import SnmpPlugin, parse_custom

O = S.parse_oid
NOW = 1_800_000_000.0
PW = "marker-community-4242"
USERS = {"monitor": ("sha", "auth-pass-1", "priv-pass-1")}


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> float:
        return self.t


def col(base: str, vals: dict) -> dict:
    return {O(base) + (i,) if isinstance(i, int) else O(base) + i: v for i, v in vals.items()}


def mib() -> dict:
    m: dict = {O("1.3.6.1.2.1.1.1.0"): b"Example Switch 9000", O("1.3.6.1.2.1.1.3.0"): S.TimeTicks(8_640_000),
               O("1.3.6.1.2.1.1.5.0"): b"sw1"}
    for base, vals in (
            ("1.3.6.1.2.1.31.1.1.1.1", {1: b"Gi1/0/1", 2: b"Gi1/0/2", 3: b"Lo0"}),
            ("1.3.6.1.2.1.2.2.1.2", {1: b"GigabitEthernet1/0/1", 2: b"GigabitEthernet1/0/2", 3: b"Loopback0"}),
            ("1.3.6.1.2.1.31.1.1.1.18", {1: b"uplink to core", 2: b"printer", 3: b""}),
            ("1.3.6.1.2.1.2.2.1.3", {1: 6, 2: 6, 3: 24}), ("1.3.6.1.2.1.31.1.1.1.15", {1: S.Gauge(1000), 2: S.Gauge(1000), 3: S.Gauge(0)}),
            ("1.3.6.1.2.1.2.2.1.5", {1: S.Gauge(10 ** 9), 2: S.Gauge(10 ** 9), 3: S.Gauge(0)}),
            ("1.3.6.1.2.1.2.2.1.7", {1: 1, 2: 1, 3: 1}), ("1.3.6.1.2.1.2.2.1.8", {1: 1, 2: 2, 3: 1}),
            ("1.3.6.1.2.1.31.1.1.1.6", {1: S.Counter64(0), 2: S.Counter64(0), 3: S.Counter64(0)}),
            ("1.3.6.1.2.1.31.1.1.1.10", {1: S.Counter64(0), 2: S.Counter64(0), 3: S.Counter64(0)}),
            ("1.3.6.1.2.1.2.2.1.14", {1: S.Counter32(0), 2: S.Counter32(0), 3: S.Counter32(0)}),
            ("1.3.6.1.2.1.2.2.1.20", {1: S.Counter32(0), 2: S.Counter32(0), 3: S.Counter32(0)}),
            ("1.3.6.1.2.1.2.2.1.13", {1: S.Counter32(0), 2: S.Counter32(0), 3: S.Counter32(0)}),
            ("1.3.6.1.2.1.2.2.1.19", {1: S.Counter32(0), 2: S.Counter32(0), 3: S.Counter32(0)}),
            # HOST-RESOURCES
            ("1.3.6.1.2.1.25.3.3.1.2", {196608: 30, 196609: 50}),
            ("1.3.6.1.2.1.25.2.3.1.2", {1: O("1.3.6.1.2.1.25.2.1.2"), 2: O("1.3.6.1.2.1.25.2.1.4"), 3: O("1.3.6.1.2.1.25.2.1.4"),
                                        4: O("1.3.6.1.2.1.25.2.1.3")}),
            ("1.3.6.1.2.1.25.2.3.1.3", {1: b"Physical memory", 2: b"/", 3: b"/run/lock", 4: b"Swap"}),
            ("1.3.6.1.2.1.25.2.3.1.4", {1: 1024, 2: 4096, 3: 4096, 4: 1024}),
            ("1.3.6.1.2.1.25.2.3.1.5", {1: 1000, 2: 1000, 3: 1000, 4: 1000}),
            ("1.3.6.1.2.1.25.2.3.1.6", {1: 990, 2: 500, 3: 990, 4: 10}),
            # ENTITY-SENSOR
            ("1.3.6.1.2.1.47.1.1.1.1.7", {10: b"CPU board", 11: b"Fan 1", 12: b"PSU"}),
            ("1.3.6.1.2.1.99.1.1.1.1", {10: 8, 11: 10, 12: 8}), ("1.3.6.1.2.1.99.1.1.1.2", {10: 9, 11: 9, 12: 8}),
            ("1.3.6.1.2.1.99.1.1.1.3", {10: 1, 11: 0, 12: 0}), ("1.3.6.1.2.1.99.1.1.1.4", {10: 480, 11: 5400, 12: 61500}),
            ("1.3.6.1.2.1.99.1.1.1.5", {10: 1, 11: 1, 12: 1}),
            # Printer-MIB
            ("1.3.6.1.2.1.43.11.1.1.4", {1: 3, 2: 3, 3: 4}), ("1.3.6.1.2.1.43.11.1.1.6", {1: b"Black Toner", 2: b"Cyan Toner", 3: b"Waste Toner"}),
            ("1.3.6.1.2.1.43.11.1.1.8", {1: 100, 2: 100, 3: 100}), ("1.3.6.1.2.1.43.11.1.1.9", {1: 80, 2: -3, 3: 10}),
            ("1.3.6.1.2.1.43.8.2.1.13", {1: b"Tray 1", 2: b"Tray 2"}), ("1.3.6.1.2.1.43.8.2.1.9", {1: 250, 2: 500}),
            ("1.3.6.1.2.1.43.8.2.1.10", {1: 200, 2: 250}),
            # a custom enterprise object
            ("1.3.6.1.4.1.99999.1", {1: 725, 2: 2, 3: b"fan ok", 4: S.Counter32(0)})):
        m.update(col(base, vals))
    # UPS-MIB
    m.update({O("1.3.6.1.2.1.33.1.2.1.0"): 2, O("1.3.6.1.2.1.33.1.2.2.0"): 0, O("1.3.6.1.2.1.33.1.2.3.0"): 42,
              O("1.3.6.1.2.1.33.1.2.4.0"): 100, O("1.3.6.1.2.1.33.1.2.7.0"): 27, O("1.3.6.1.2.1.33.1.4.1.0"): 3,
              O("1.3.6.1.2.1.33.1.6.1.0"): S.Gauge(0), O("1.3.6.1.2.1.33.1.4.4.1.5.1"): 35})
    return m


@pytest.fixture
async def agents():
    made = []

    async def make(**kw):
        a = FakeSnmp(mib(), community=PW, **kw)
        await a.start()
        made.append(a)
        return a

    yield make
    for a in made:
        a.stop()


def mk(agent: FakeSnmp, clock=None, secrets=None, **config) -> Harness:
    cfg = {"host": "127.0.0.1", "port": agent.port, "timeout": 0.3, "profiles": ["if_mib"], **config}
    h = Harness(SnmpPlugin(now=clock or (lambda: NOW)), cfg, secrets if secrets is not None else {"community": PW}, interval=60.0)
    return h


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(SnmpPlugin.config_schema)
    validate_options(SnmpPlugin, {"id": "s", "type": "snmp", "host": "sw1.example.net", "version": "3", "profiles": ["ups"]})
    for bad in ({"id": "s", "type": "snmp"}, {"id": "s", "type": "snmp", "host": "h", "version": "1"},
                {"id": "s", "type": "snmp", "host": "h", "port": 0}, {"id": "s", "type": "snmp", "host": "h", "token": "x"},
                {"id": "s", "type": "snmp", "host": "h", "severity": {"on_battery": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SnmpPlugin, bad)
    ok = {"host": "h", "profiles": ["if_mib"], "oids": ["a=1.3.6.1.2.1.1.3.0 scale=0.01"]}
    assert SnmpPlugin.check_config(ok, interval=60) is None
    assert SnmpPlugin.check_config(ok, interval=5) == (["interval"], "interval-too-short")
    assert SnmpPlugin.check_config({**ok, "oids": ["a=bogus"]})[1] == "invalid-oid-line"
    assert SnmpPlugin.check_config({**ok, "oids": ["a=1.3.6.1.2.1.1.3.0", "a=1.3.6.1.2.1.1.5.0"]})[1] == "duplicate-name"
    assert SnmpPlugin.check_config({"host": "h", "profiles": ["nope"]})[1] == "unknown-profile"
    assert SnmpPlugin.check_config({"host": "h", "profiles": []})[1] == "nothing-to-read"
    assert SnmpPlugin.check_config({"host": "h"}) is None                  # no profiles given: the default (if_mib) applies
    assert not any(k in SnmpPlugin.config_schema["properties"] for k in ("community", "user", "auth_key", "priv_key"))
    assert set(SnmpPlugin.secrets) == {"community", "user", "auth_key", "priv_key"}


def test_custom_line_parsing():
    c = parse_custom('temp=1.3.6.1.4.1.99999.1.1 scale=0.1 unit=C warn=60 crit=75 map=1:up:ok,2:crit', 1)
    assert c["name"] == "temp" and c["oid"][-1] == 1 and c["scale"] == 0.1 and c["map"] == {1: ("up", Severity.OK), 2: ("2", Severity.CRIT)}
    for bad in ("", "x", "x=1", "x=1.3.6 nope=1", "x=1.3.6.1.4.1.9 scale=0", "x=1.3.6.1.4.1.9 map=a", "x=1.3.6.1.4.1.9 map=1:2:3:4", "=1.3.6.1.4.1.9"):
        with pytest.raises(ValueError):
            parse_custom(bad, 1)


async def test_if_mib_items_rates_errors_and_watch(agents):
    a = await agents()
    clock = Clock()
    h = mk(a, clock, watch=["Gi1/0/*"], errors_per_min=10)
    s1 = await h.plugin.poll(h.ctx)
    it = by_key(s1)
    assert "if/3" not in it                                          # loopback hidden by default
    assert it["if/1"].severity is Severity.OK and "uplink to core" in it["if/1"].title
    assert it["if/2"].severity is Severity.CRIT and it["if/2"].detail == "down"
    assert s1.facts["if_up"] == 1 and s1.facts["if_down"] == 1 and s1.facts["name"] == "sw1" and s1.facts["uptime"] == 86400.0
    first = [r for r in s1.facts["rows"] if r["name"] == "Gi1/0/1"][0]
    assert first["in_bps"] is None and first["speed_bps"] == 1e9     # no rate on the first poll
    clock.t += 30
    a.mib[O("1.3.6.1.2.1.31.1.1.1.6") + (1,)] = S.Counter64(3_750_000)          # 3.75 MB in 30 s = 1 Mbit/s
    a.mib[O("1.3.6.1.2.1.31.1.1.1.10") + (1,)] = S.Counter64(375_000)
    a.mib[O("1.3.6.1.2.1.2.2.1.14") + (1,)] = S.Counter32(30)                    # 30 errors in 30 s = 60 per minute
    s2 = await h.plugin.poll(h.ctx)
    row = [r for r in s2.facts["rows"] if r["name"] == "Gi1/0/1"][0]
    assert row["in_bps"] == pytest.approx(1_000_000) and row["out_bps"] == pytest.approx(100_000)
    assert by_key(s2)["if/1"].severity is Severity.WARN and "errors" in by_key(s2)["if/1"].detail
    assert by_key(s2)["if/1"].labels["rx_bps"] == "1000000"
    clock.t += 60                                                      # no new errors: the warning clears
    s3 = await h.plugin.poll(h.ctx)
    assert by_key(s3)["if/1"].severity is Severity.OK
    a.mib[O("1.3.6.1.2.1.2.2.1.8") + (2,)] = 1                         # link comes back: critical clears
    assert by_key(await h.plugin.poll(h.ctx))["if/2"].severity is Severity.OK
    a.mib[O("1.3.6.1.2.1.2.2.1.7") + (2,)] = 2
    a.mib[O("1.3.6.1.2.1.2.2.1.8") + (2,)] = 2                         # administratively down is not a problem
    it = by_key(await h.plugin.poll(h.ctx))
    assert it["if/2"].severity is Severity.OK and "administratively" in it["if/2"].detail


async def test_if_mib_without_watch_is_never_down_and_patterns_and_counter_wrap(agents):
    a = await agents()
    clock = Clock()
    h = mk(a, clock, interfaces=["uplink*", "Gi1/0/2", "Lo*"], ignore=["Lo0"])
    snap = await h.plugin.poll(h.ctx)
    it = by_key(snap)
    assert set(it) == {"if/1", "if/2"} and it["if/2"].severity is Severity.OK     # nothing watched: down is plain info
    h2 = mk(a, clock)
    assert h2.plugin._rate("k", NOW, S.Counter32(4_294_967_000)) is None
    assert h2.plugin._rate("k", NOW + 10, S.Counter32(296)) == pytest.approx(59.2)  # 32-bit wrap
    h2.plugin._rate("c", NOW, S.Counter64(10))
    assert h2.plugin._rate("c", NOW + 10, S.Counter64(5)) is None                     # a reset is not a wrap


async def test_host_resources(agents):
    a = await agents()
    h = mk(a, profiles=["host_resources"], storage_ignore=["/run*"], storage_warn=40, storage_crit=90)
    snap = await h.plugin.poll(h.ctx)
    it = by_key(snap)
    assert it["cpu"].detail == "40% over 2 cores" and snap.facts["cpu"] == 40.0
    assert it["storage/2"].severity is Severity.WARN and "50%" in it["storage/2"].detail
    assert "storage/3" not in it and "storage/4" not in it                     # ignored; swap is not listed
    assert it["storage/1"].severity is Severity.OK and snap.facts["ram_percent"] == 99.0   # RAM is shown, never judged
    a.mib[O("1.3.6.1.2.1.25.2.3.1.6") + (2,)] = 950
    assert by_key(await h.plugin.poll(h.ctx))["storage/2"].severity is Severity.CRIT
    a.mib[O("1.3.6.1.2.1.25.3.3.1.2") + (196608,)] = 100
    a.mib[O("1.3.6.1.2.1.25.3.3.1.2") + (196609,)] = 98
    assert by_key(await h.plugin.poll(h.ctx))["cpu"].severity is Severity.CRIT


async def test_ups_appears_and_clears(agents):
    a = await agents()
    h = mk(a, profiles=["ups"])
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["ups/power"].severity is Severity.OK and it["ups/battery"].severity is Severity.OK and it["ups/load"].detail == "35%"
    assert s.facts["ups_charge"] == 100 and s.facts["on_battery"] is False and s.facts["ups_load"] == 35
    a.mib[O("1.3.6.1.2.1.33.1.4.1.0")] = 5
    a.mib[O("1.3.6.1.2.1.33.1.2.2.0")] = 120
    a.mib[O("1.3.6.1.2.1.33.1.2.4.0")] = 45
    it = by_key(await h.plugin.poll(h.ctx))
    assert it["ups/power"].severity is Severity.WARN and "42 min left" in it["ups/power"].detail
    assert it["ups/battery"].severity is Severity.WARN
    a.mib[O("1.3.6.1.2.1.33.1.2.1.0")] = 3
    a.mib[O("1.3.6.1.2.1.33.1.2.4.0")] = 12
    assert by_key(await h.plugin.poll(h.ctx))["ups/battery"].severity is Severity.CRIT
    for k, v in ((O("1.3.6.1.2.1.33.1.4.1.0"), 3), (O("1.3.6.1.2.1.33.1.2.2.0"), 0), (O("1.3.6.1.2.1.33.1.2.1.0"), 2),
                 (O("1.3.6.1.2.1.33.1.2.4.0"), 100)):
        a.mib[k] = v
    it = by_key(await h.plugin.poll(h.ctx))
    assert it["ups/power"].severity is Severity.OK and it["ups/battery"].severity is Severity.OK


async def test_printer_supplies_trays_jams(agents):
    a = await agents()
    h = mk(a, profiles=["printer"])
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["supply/1"].severity is Severity.OK and it["supply/1"].detail == "80% left"
    assert it["supply/2"].detail == "some remain" and it["supply/3"].detail == "10% full" and it["supply/3"].severity is Severity.OK
    assert it["tray/1"].detail == "80% left" and s.facts["printer_jams"] == 0
    a.mib[O("1.3.6.1.2.1.43.11.1.1.9") + (1,)] = 10
    a.mib[O("1.3.6.1.2.1.43.11.1.1.9") + (3,)] = 97
    a.mib[O("1.3.6.1.2.1.43.8.2.1.10") + (2,)] = 0
    a.mib.update({O("1.3.6.1.2.1.43.18.1.1.2") + (1, 1): 3, O("1.3.6.1.2.1.43.18.1.1.7") + (1, 1): 8,
                  O("1.3.6.1.2.1.43.18.1.1.8") + (1, 1): b"jam in \x1b[31mfuser"})
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["supply/1"].severity is Severity.WARN and it["supply/3"].severity is Severity.CRIT
    assert it["tray/2"].severity is Severity.CRIT and it["alert/1.1"].severity is Severity.CRIT and s.facts["printer_jams"] == 1
    a.mib[O("1.3.6.1.2.1.43.11.1.1.9") + (1,)] = 0
    assert by_key(await h.plugin.poll(h.ctx))["supply/1"].detail == "empty"
    a.mib[O("1.3.6.1.2.1.43.11.1.1.9") + (1,)] = 90                       # a new cartridge: it clears
    assert by_key(await h.plugin.poll(h.ctx))["supply/1"].severity is Severity.OK


async def test_entity_sensor_scaling(agents):
    a = await agents()
    h = mk(a, profiles=["entity_sensor"], temp_warn=40, temp_crit=70)
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["sensor/10"].detail == "48.0 C" and it["sensor/10"].severity is Severity.WARN   # 480, one decimal place
    assert it["sensor/12"].detail == "61.5 C"          # milli-degrees: 61500 x 10^-3
    assert "sensor/11" not in it and s.facts["temperature"] == pytest.approx(61.5)


async def test_custom_oids(agents):
    a = await agents()
    clock = Clock()
    h = mk(a, clock, profiles=[], oids=["temp=1.3.6.1.4.1.99999.1.1 scale=0.1 unit=C warn=70 crit=80",
                                        "fan=1.3.6.1.4.1.99999.1.2 map=\"1:ok,2:fan failed:crit\"",
                                        "note=1.3.6.1.4.1.99999.1.3", "gone=1.3.6.1.4.1.99999.9.9",
                                        "pkts=1.3.6.1.4.1.99999.1.4 rate=yes unit=/s"])
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["oid/temp"].severity is Severity.WARN and it["oid/temp"].detail == "72.5 C"
    assert it["oid/fan"].severity is Severity.CRIT and it["oid/fan"].detail == "fan failed"
    assert it["oid/note"].detail == "fan ok" and it["oid/gone"].severity is Severity.UNKNOWN
    assert s.facts["oid_temp"] == 72.5
    clock.t += 10
    a.mib[O("1.3.6.1.4.1.99999.1.4")] = S.Counter32(500)
    a.mib[O("1.3.6.1.4.1.99999.1.1")] = 900
    it = by_key(await h.plugin.poll(h.ctx))
    assert it["oid/pkts"].detail == "50 /s" and it["oid/temp"].severity is Severity.CRIT


async def test_custom_oid_number_as_text_and_default_profiles(agents):
    a = await agents()
    a.mib[O("1.3.6.1.4.1.99999.1.5")] = b" 23.5 "                       # UCD-style: a number sent as an OCTET STRING
    a.mib[O("1.3.6.1.4.1.99999.1.6")] = b"nan"
    cfg = {"host": "127.0.0.1", "port": a.port, "timeout": 0.3,
           "oids": ["load=1.3.6.1.4.1.99999.1.5 warn=20", "odd=1.3.6.1.4.1.99999.1.6 warn=1"]}
    h = Harness(SnmpPlugin(now=lambda: NOW), cfg, {"community": PW}, interval=60.0)
    s = await h.plugin.poll(h.ctx)
    it = by_key(s)
    assert it["oid/load"].severity is Severity.WARN and s.facts["oid_load"] == 23.5
    assert it["oid/odd"].severity is Severity.UNKNOWN                    # not a finite number
    assert "if/1" in it                                                  # profiles not given: if_mib by default


async def test_v3_auth_priv_and_wrong_credentials(agents):
    a = await agents(users=USERS)
    secrets = {"user": "monitor", "auth_key": "auth-pass-1", "priv_key": "priv-pass-1"}
    h = mk(a, secrets=secrets, version="3", auth_protocol="sha")
    s = await h.plugin.poll(h.ctx)
    assert by_key(s)["if/1"].severity is Severity.OK and s.facts["name"] == "sw1"
    assert a.writes == []
    for bad in ({**secrets, "auth_key": "wrong-auth-key"}, {**secrets, "user": "nobody"}):
        with pytest.raises(AuthError):
            await mk(a, secrets=bad, version="3").plugin.poll(mk(a, secrets=bad, version="3").ctx)
    h = mk(a, secrets={"user": "monitor", "auth_key": "auth-pass-1"}, version="3", security_level="authNoPriv")
    with pytest.raises(AuthError):                                      # the agent insists on privacy for this user
        await h.plugin.poll(h.ctx)
    h = mk(a, secrets={}, version="3")
    with pytest.raises(Exception, match="user|secret|required"):
        await h.plugin.poll(h.ctx)


async def test_unreachable_wrong_community_and_malformed(agents):
    a = await agents()
    h = mk(a, secrets={"community": "wrong"})
    with pytest.raises(ConnectionError, match="no reply"):
        await h.plugin.poll(h.ctx)
    silent = await agents(drop=True)
    with pytest.raises(ConnectionError):
        await mk(silent).plugin.poll(mk(silent).ctx)
    garbled = await agents(garbage=True)
    h = mk(garbled)
    with pytest.raises(ValueError, match="unexpected SNMP answer"):
        await h.plugin.poll(h.ctx)
    empty = FakeSnmp({}, community=PW)
    await empty.start()
    try:
        h = mk(empty)
        with pytest.raises(ValueError):
            await h.plugin.poll(h.ctx)
    finally:
        empty.stop()
    h = Harness(SnmpPlugin(), {"host": "127.0.0.1", "port": a.port, "profiles": ["if_mib"]}, {"community": PW}, interval=5.0)
    with pytest.raises(ValueError, match="at least"):
        await h.plugin.poll(h.ctx)


async def test_only_reads_and_secret_never_leaks(agents, caplog):
    caplog.set_level(logging.DEBUG)
    a = await agents(users=USERS)
    h = mk(a, watch=["*"], profiles=["if_mib", "host_resources", "ups", "printer", "entity_sensor"])
    snap = await h.plugin.poll(h.ctx)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str, ensure_ascii=False) + caplog.text
    assert PW not in blob
    assert a.violations == [] and a.writes == [] and set(a.kinds) <= {S.GET, S.GETBULK}
    marker = "marker-priv-key-9999"
    a2 = await agents(users={"monitor": ("sha", "marker-auth-key-9999", marker)})
    h = mk(a2, secrets={"user": "monitor", "auth_key": "marker-auth-key-9999", "priv_key": marker}, version="3")
    snap = await h.plugin.poll(h.ctx)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob and "marker-auth-key-9999" not in blob and "monitor" not in blob
    assert a2.writes == []


async def test_text_from_the_agent_is_cleaned(agents):
    a = await agents()
    a.mib[O("1.3.6.1.2.1.31.1.1.1.1") + (1,)] = b"Gi1\x1b[31m\x07evil" + b"x" * 200
    snap = await mk(a).plugin.poll(mk(a).ctx)
    title = by_key(snap)["if/1"].title
    assert "\x1b" not in title and "\x07" not in title and len(title) < 100


async def test_test_method(agents):
    a = await agents()
    h = mk(a)
    out = await h.plugin.test(h.ctx)
    assert out.startswith("sw1: Example Switch 9000") and ", up " in out
    with pytest.raises(ConnectionError):
        h = mk(a, secrets={"community": "wrong"})
        await h.plugin.test(h.ctx)


# ---- widgets

def _facts(down=True):
    rows = [{"group": "interfaces", "name": "Gi1/0/1", "alias": "uplink", "text": "up", "sev": "ok", "in_bps": 912_000_000.0,
             "out_bps": 45_000_000.0, "speed_bps": 1e9, "err_per_min": 0.0, "oper": "up", "admin": "up", "watched": True,
             "history": [1e6, 5e6, 2e7, 9e7, 4e8, 3e8, 5e8, 9e8, 1e8, 2e8]},
            {"group": "interfaces", "name": "Gi1/0/2", "alias": "printer", "text": "down", "sev": "crit" if down else "ok", "in_bps": None,
             "out_bps": None, "speed_bps": 1e9, "err_per_min": None, "oper": "down", "admin": "up", "watched": True, "history": []},
            {"group": "ups", "name": "Battery", "text": "normal, 100% charge", "value": 100.0, "unit": "%", "sev": "ok", "history": []},
            {"group": "ups", "name": "Load", "text": "35%", "value": 35.0, "unit": "%", "sev": "ok", "history": []},
            {"group": "supplies", "name": "Black Toner", "text": "10% left", "value": 10.0, "unit": "%", "sev": "warn", "history": []},
            {"group": "custom", "name": "temp", "text": "72.5 C", "value": 72.5, "unit": "C", "sev": "crit", "history": []}]
    return {"rows": rows, "name": "sw1"}


def test_widget_goldens():
    w = SnmpPlugin.widgets
    view = view_of(Snapshot(items=(), facts=_facts()), now=NOW)
    check_golden("snmp_interfaces", w["interfaces"]({}), view)
    check_golden("snmp_table", w["table"]({}), view)
    check_golden("snmp_table_ups", w["table"]({"group": "ups"}), view)
    check_golden("snmp_value", w["value"]({"metric": "temp"}), view)
    check_golden("snmp_value_stale", w["value"]({"metric": "Battery"}), view_of(Snapshot(items=(), facts=_facts()), now=NOW, age=600, state=SourceState.STALE))
    check_golden("snmp_interfaces_empty", w["interfaces"]({}), view_of(Snapshot(items=(), facts={}), now=NOW))
