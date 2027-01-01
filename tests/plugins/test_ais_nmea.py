"""The ais plugin's raw NMEA inputs against a fake TCP stream and a UDP sender (synthetic vessels, observer 0/0)."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes import ais_nmea as F
from tests.plugins.harness import Harness
from ttywall.core.state import SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins import _ais as M
from ttywall.plugins import _ais_nmea as N
from ttywall.plugins.ais import AisPlugin
from ttywall.plugins.base import validate_options

NOW = 1_800_000_000.0
HERE = {"location": "0,0"}


def cfg(**more):
    return {"id": "a", "type": "ais", **more}


class Model:
    """The table and the plugin without a network; ``t`` is both clocks."""

    def __init__(self, secrets=HERE, **config) -> None:
        self.t = NOW
        self.plugin = AisPlugin(now=lambda: self.t)
        self.h = Harness(self.plugin, {"input": "nmea_tcp", "host": "192.0.2.10", **config}, secrets, interval=10)
        self.table = self.plugin._nmea_table(self.h.ctx)
        self.start = NOW

    def feed(self, lines, dt: float = 0.0):
        self.t += dt
        for line in lines:
            self.table.line(line, self.t, self.t)
        return self.snap()

    def snap(self):
        return self.plugin.nmea_snapshot(self.h.ctx, self.table, self.t, self.t - self.start)


def keys(snap):
    return {i.key: i for i in snap.items}


def listed(snap):
    return {v.label: v for v in M.vessels_of(snap.facts)}


def moves(snap):
    return [line.split("\t")[1:3] for line in snap.facts["movements"].split("\n") if line]


def text_of(snap) -> str:
    return json.dumps(dict(snap.facts)) + repr(snap.items)


# ---- options ----------------------------------------------------------------------------------------------------


def test_options():
    ok = (cfg(input="nmea_tcp", host="192.0.2.10", port=5010, silence=60, own_ship=True),
          cfg(input="nmea_udp"), cfg(input="nmea_udp", bind="0.0.0.0", listen_port=10111,
                                     allow_from=["192.0.2.10", "198.51.100.0/24", "2001:db8::1"]))
    for c in ok:
        validate_options(AisPlugin, c)
    for bad in (cfg(input="nmea_tcp"), cfg(input="nmea_tcp", host="http://192.0.2.10"),
                cfg(input="nmea_tcp", host="192.0.2.10:5010"), cfg(input="nmea_serial"),
                cfg(input="nmea_udp", bind=""), cfg(input="nmea_udp", bind="receiver.example.com"),
                cfg(input="nmea_udp", allow_from=["everyone"]), cfg(input="nmea_udp", listen_port=0)):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AisPlugin, bad)
    assert AisPlugin.listen_claims(cfg(input="nmea_udp")) == [("udp", "127.0.0.1", 10110, "listen_port")]
    assert AisPlugin.listen_claims(cfg(input="nmea_tcp", host="192.0.2.10")) == []
    assert AisPlugin.listen_claims(cfg(url="http://192.0.2.10:8100")) == []


# ---- the model --------------------------------------------------------------------------------------------------


def test_the_same_table_widgets_and_facts():
    m = Model()
    snap = m.feed(F.fleet())
    assert set(keys(snap)) == {"receiver/feed"} and keys(snap)["receiver/feed"].detail == "6 vessels"
    vs = listed(snap)
    assert list(vs)[0] == "TEST FERRY 3" and len(vs) == 6
    c = vs["TEST CARGO 1"]
    assert (c.type, c.destination, c.eta, c.mmsi, c.length, c.beam, c.speed, c.course, c.heading) == \
        ("CGO", "TESTPORT", "24 Dec 06:00", "199000001", 130, 20, 12.4, 88, 90)
    assert (c.east, c.north) == (pytest.approx(2.22, abs=0.02), pytest.approx(0.74, abs=0.02))
    assert vs["TEST YACHT 4"].type == "PLS" and vs["TEST YACHT 4"].cls == "class_b"
    assert vs["TEST TANKER 2"].cls == "tanker" and vs["TEST FERRY 3"].status == 5
    assert (snap.facts["under_way"], snap.facts["with_position"], snap.facts["bad_sentences"]) == (4, 6, 0)
    assert "messages_per_min" not in snap.facts  # not a minute yet
    assert m.feed([], 61).facts["messages_per_min"] == 0


def test_no_coordinate_is_kept_or_published(caplog):
    caplog.set_level(logging.DEBUG)
    m = Model()
    snap = m.feed(F.fleet())
    rows = repr(list(m.table.vessels.values())) + text_of(snap) + caplog.text
    assert "lat" not in rows.replace("relat", "") and "'lon'" not in rows
    assert str(F.degrees(1.2))[:6] not in rows


def test_without_the_location_there_are_no_distances():
    m = Model(secrets={}, max_range=1)
    snap = m.feed(F.fleet())
    assert snap.facts["with_position"] == 0 and snap.facts["count"] == 6  # max_range cannot apply
    assert "nearest_nm" not in snap.facts
    assert keys(snap)["receiver/feed"].detail.endswith("no distances without the location secret")
    assert all(r.get("pos") is None for r in m.table.vessels.values())


def test_max_range_is_applied_before_the_table():
    m = Model(max_range=2, distress=True)
    m.feed(F.fleet() + F.class_a(970000001, 30, 30, status=14))
    assert set(m.plugin._table) == {199000001, 199000003, 199000004, 199000005, 970000001}
    assert "distress/970000001" in keys(m.snap())
    assert Model(max_range=2).feed(F.class_a(970000001, 30, 30)).facts["count"] == 0  # distress off


def test_identity_holds_for_nmea_too():
    blob = text_of(Model(identity="commercial").feed(F.fleet()))
    for hidden in ("YACHT", "TSTY4", "SAIL 5", "FISHER", "199000004", "199000005", "199000006"):
        assert hidden not in blob
    assert "TEST CARGO 1" in blob
    blob = text_of(Model(identity="none").feed(F.fleet()))
    for hidden in ("TEST CARGO", "TESTPORT", "NORTH PIER", "TST1", "199000"):
        assert hidden not in blob
    # a class A position without the static data yet is nameless; class B stays class B whatever follows
    snap = Model(identity="commercial").feed(F.class_a(199000001, 1, 1))
    assert list(listed(snap)) == ["vessel #1"]
    snap = Model(identity="commercial").feed(F.class_b(199000004, 1, 1) + F.static(199000004, "TEST SPOOF"))
    assert "SPOOF" not in text_of(snap)


def test_hidden_by_default_and_own_ship():
    buoy = F.sentences(F.Payload(9, 199000009).u(100, 12).u(90, 10).u(0, 1).u(600000 // 100, 28).u(0, 27).u(450, 12)
                       .u(0, 40))
    base = F.sentences(F.Payload(4, 1990000).u(0, 40).u(0, 1).u(6000, 28).u(6000, 27).u(0, 34))
    assert Model().feed(buoy + base).facts["count"] == 0
    assert Model(hide=[]).feed(buoy + base).facts["count"] == 2
    own = F.class_a(199000001, 1, 1, talker="AIVDO")
    assert Model().feed(own).facts["count"] == 0 and Model(own_ship=True).feed(own).facts["count"] == 1


def test_a_jumping_position_is_dropped():
    m = Model()
    m.feed(F.class_a(199000001, 1, 1, 10))
    snap = m.feed(F.class_a(199000001, 20, 1, 30), 10)
    assert snap.facts["jumps_dropped"] == 1 and listed(snap)["vessel #1"].speed == 10
    assert m.feed(F.class_a(199000001, 1.1, 1, 10), 10).facts["jumps_dropped"] == 1
    # three in a row: the old position was the wrong one
    for _ in range(3):
        snap = m.feed(F.class_a(199000001, 20, 1, 30), 10)
    assert M.vessels_of(snap.facts)[0].east == pytest.approx(37.04, abs=0.1)
    assert snap.facts["jumps_dropped"] == 3  # the one believed in the end was not dropped


def test_long_range_never_overrides_a_fresh_exact_position():
    m = Model()
    m.feed(F.class_a(199000001, 1.0, 1.0, 10))
    snap = m.feed(F.long_range(199000001, 1.5, 1.0, speed=20), 10)
    assert M.vessels_of(snap.facts)[0].speed == 10
    snap = m.feed(F.long_range(199000001, 3.0, 1.0, speed=20), 200)
    assert M.vessels_of(snap.facts)[0].speed == 20
    assert M.vessels_of(snap.facts)[0].east == pytest.approx(5.56, abs=0.2)


def test_safety_text_only_when_on_and_without_the_mmsi_in_the_key():
    msg = F.safety(199000001, "TEST SECURITE DRIFTING LOG")
    assert not any(k.startswith("safety/") for k in keys(Model().feed(msg)))
    m = Model(safety_messages=True, safety_ttl=60, identity="none")
    snap = m.feed(msg)
    item = keys(snap)["safety/nmea_1"]
    assert item.severity == Severity.INFO and item.detail == "vessel #1: TEST SECURITE DRIFTING LOG"
    assert "199000" not in text_of(snap)
    assert [k for k in keys(m.feed(msg, 40)) if k.startswith("safety/")] == ["safety/nmea_1"]
    assert "safety/nmea_1" in keys(m.feed([], 40)) and "safety/nmea_1" not in keys(m.feed([], 40))
    for i in range(100):
        m.feed(F.safety(199000001, f"TEST {i}"))
    assert len(m.table._safety) == N.MAX_SAFETY


def test_what_was_there_is_not_first_heard_and_departures_work():
    m = Model(expire=7200)
    assert moves(m.feed(F.class_a(199000001, 1, 1, 0, status=5))) == []
    assert moves(m.feed(F.class_a(199000002, 1, 1, 5), 180)) == []  # still settling
    m.feed([], 200)
    assert moves(m.feed(F.class_a(199000003, 1, 1, 5), 200)) == [["IN", "vessel #3"]]
    m.feed(F.class_a(199000001, 1, 1, 0, status=5), 200)
    m.feed(F.class_a(199000001, 1.1, 1, 6, status=0), 10)
    assert moves(m.snap())[0] == ["DEP", "vessel #1"]


def test_a_silent_feed_makes_no_departures_or_arrivals():
    m = Model(expire=600)
    m.feed(F.class_a(199000001, 1, 1, 5))
    for _ in range(3):
        m.feed(F.class_a(199000001, 1, 1, 5), 200)
    assert m.plugin._loaded
    m.t += 900  # the receiver was off, as _run_nmea sees it
    m.table.line(F.class_a(199000002, 1, 1, 5)[0], m.t, m.t)
    m.plugin._resume(m.table, 600)
    m.start = m.t
    assert moves(m.snap()) == []
    assert moves(m.feed(F.class_a(199000001, 1, 1, 5), 60)) == []


def test_expiry_and_bounds(monkeypatch):
    m = Model(expire=60)
    m.feed(F.fleet())
    assert m.feed([], 61).facts["count"] == 0 and not m.table.vessels
    monkeypatch.setattr(N, "MAX_VESSELS", 10)
    monkeypatch.setattr("ttywall.plugins.ais.MAX_NUMBERS", 20)
    m = Model()
    for i in range(100):
        m.feed(F.class_a(199100000 + i, 1, 1), 1)
    assert list(m.table.vessels) == [199100000 + i for i in range(90, 100)]
    assert len(m.plugin._numbers) <= 20
    assert len(set(listed(m.snap()))) == 10  # numbers stay distinct


# ---- TCP ----------------------------------------------------------------------------------------------------------


@pytest.fixture
async def server():
    s = F.FakeNmea()
    await s.start()
    yield s
    await s.stop()  # fails the test if the source wrote anything


def live(secrets=HERE, **config) -> Harness:
    plugin = AisPlugin()
    plugin.publish_every = 0.05
    plugin.reconnect = (0.05, 0.2)
    return Harness(plugin, config, secrets, interval=10)


def count(h: Harness) -> int:
    return h.snaps[-1].facts["count"] if h.snaps else -1


def failed(h: Harness, what: str) -> bool:
    return any(s is SourceState.FAILED and what in (e or "") for s, e in h.statuses)


async def test_tcp_reads_and_never_writes(server):
    server.greeting = F.fleet()
    h = live(input="nmea_tcp", host="127.0.0.1", port=server.port)
    h.start()
    await h.until(lambda: count(h) == 6)
    await h.stop()
    assert server.received == b""


async def test_tcp_silence_fails_keeps_the_table_and_reconnects(server):
    server.greeting = F.fleet()
    h = live(input="nmea_tcp", host="127.0.0.1", port=server.port, silence=0.4)
    h.start()
    await h.until(lambda: count(h) == 6)
    server.greeting = ["$GPGGA,not AIS*00"]
    await h.until(lambda: failed(h, "no AIS sentences for 0.4 s"))
    await h.until(lambda: server.connections >= 2)
    n = len(h.snaps)
    await asyncio.sleep(0.2)
    assert len(h.snaps) == n  # freshness follows sentences, not the connection
    server.greeting = []
    server.send(F.class_a(199000001, 1.2, 0.4, 12.4))
    await h.until(lambda: len(h.snaps) > n)
    assert count(h) == 6
    await h.stop()


async def test_tcp_refused_and_closed(server):
    port = server.port
    server.greeting = F.class_a(199000001, 1, 1)
    h = live(input="nmea_tcp", host="127.0.0.1", port=port, silence=0.3)
    h.start()
    await h.until(lambda: count(h) == 1)
    server.drop()
    await h.until(lambda: server.connections >= 2)
    await h.stop()
    server.server.close()
    await server.server.wait_closed()
    h = live(input="nmea_tcp", host="127.0.0.1", port=port)
    h.start()
    await h.until(lambda: failed(h, f"cannot connect to the NMEA source (port {port})"))
    assert "127.0.0.1" not in str(h.statuses)
    await h.stop()


async def test_a_name_that_cannot_be_looked_up_is_a_failed_connection():
    h = live(input="nmea_tcp", host="a..example.com", port=10110)
    h.start()
    await h.until(lambda: failed(h, "cannot connect to the NMEA source (port 10110)"))
    await h.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await h.plugin.test(h.ctx)


async def test_movements_settle_again_after_a_silence(server):
    server.greeting = F.fleet()
    h = live(input="nmea_tcp", host="127.0.0.1", port=server.port, silence=0.3)
    calls = []
    real = h.plugin._resume
    h.plugin._resume = lambda *a: (calls.append(a), real(*a))
    h.start()
    await h.until(lambda: count(h) == 6)
    server.greeting = []
    await h.until(lambda: failed(h, "no AIS sentences"))
    assert not calls
    await h.until(lambda: server.connections >= 2)
    n = len(h.snaps)
    server.send(F.class_a(199000001, 1.2, 0.4, 12.4))
    await h.until(lambda: len(h.snaps) > n)
    assert len(calls) == 1
    await h.stop()


async def test_tcp_test_button(server, monkeypatch):
    monkeypatch.setattr("ttywall.plugins.ais.TEST_READ_S", 0.3)
    server.greeting = F.fleet()
    h = live(input="nmea_tcp", host="127.0.0.1", port=server.port)
    out = await h.plugin.test(h.ctx)
    assert out.startswith(f"NMEA on port {server.port}: {len(F.fleet())} sentences, ") and out.endswith(" 6 vessels")
    server.greeting = []
    with pytest.raises(ConnectionError, match="no AIS sentence"):
        await h.plugin.test(h.ctx)
    await h.stop()


# ---- UDP ----------------------------------------------------------------------------------------------------------


async def udp_live(**config) -> tuple[Harness, int, list]:
    port = F.free_udp_port()
    h = live(input="nmea_udp", listen_port=port, **config)
    opened = []
    real = h.plugin._open_udp

    async def spy(ctx, table):
        opened.append(await real(ctx, table))
        return opened[-1]

    h.plugin._open_udp = spy
    h.start()
    await h.until(lambda: bool(opened))
    return h, port, opened


async def test_udp_binds_loopback_by_default_and_never_replies():
    h, port, opened = await udp_live()
    sock = opened[0].transport.get_extra_info("socket")
    assert sock.getsockname() == ("127.0.0.1", port)
    assert F.send_udp(port, F.fleet()) == b""  # two-part messages come in two datagrams
    await h.until(lambda: count(h) == 6)
    assert "TEST CARGO 1" in h.last.facts["names"] and h.last.facts["senders_refused"] == 0
    await h.stop()


async def test_udp_allow_from_drops_other_senders():
    h, port, opened = await udp_live(allow_from=["127.0.0.2/32"])
    F.send_udp(port, F.class_a(199000001, 1, 1), source="127.0.0.1")
    await asyncio.sleep(0.1)
    assert opened[0].refused == 1 and not h.snaps
    F.send_udp(port, F.class_a(199000002, 1, 1), source="127.0.0.2")
    await h.until(lambda: count(h) == 1)
    assert h.last.facts["senders_refused"] == 1
    await h.stop()


async def test_udp_silence_fails_and_the_port_is_freed():
    h, port, _ = await udp_live(silence=0.2)
    await h.until(lambda: failed(h, "no AIS sentences for 0.2 s"))
    await h.stop()
    again, _, opened = await udp_live()
    await again.stop()
    assert opened


async def test_udp_test_button(monkeypatch):
    monkeypatch.setattr("ttywall.plugins.ais.TEST_READ_S", 0.3)
    port = F.free_udp_port()
    h = live(input="nmea_udp", listen_port=port)
    task = asyncio.create_task(h.plugin.test(h.ctx))
    await asyncio.sleep(0.1)
    F.send_udp(port, F.class_a(199000001, 1, 1))
    assert await task == f"NMEA on udp port {port}: 1 sentences, 1 messages, 1 vessels"
    with pytest.raises(ConnectionError, match="no AIS sentence on udp port"):
        await h.plugin.test(h.ctx)
    await h.stop()
