"""adsb plugin, SBS-1 stream (input sbs, and fr24_receiver with a stream port): parser, table, plugin over a fake TCP
server, combined mode with the FR24 box's HTTP status, Test button."""

from __future__ import annotations

import asyncio

import pytest

from tests.plugins.fakes.adsb import NOW0
from tests.plugins.fakes.fr24 import GPS_LAT, GPS_LON, PASSWORD, USER, FakeFr24
from tests.plugins.fakes.sbs import FakeSbs, msg, traffic
from tests.plugins.harness import Harness
from ttywall.plugin_api import AuthError
from ttywall.plugins import _sbs
from ttywall.plugins import adsb as adsb_mod
from ttywall.plugins._sbs import SbsTable
from ttywall.plugins.adsb import AdsbPlugin
from ttywall.plugins.base import validate_options


# ---- table ------------------------------------------------------------------------------------------------------


def feed(t: SbsTable, lines, now=NOW0):
    t.feed("".join(l + "\r\n" for l in lines).encode(), now)


def test_message_types():
    t = SbsTable()
    feed(t, traffic() + [msg(2, "A00002", gs=12, trk=180, lat=0.2, lon=0.3, ground=-1),
                         msg(5, "A00003", flight="TST9", alt=1000), msg(7, "A00003", alt=1100, ground=0),
                         msg(8, "A00004", ground=-1)])
    a = t.ac["a00001"]
    assert (a["flight"], a["alt"], a["gs"], a["trk"], a["vs"], a["sq"], a["ground"]) == ("TST123", 35000, 450.0, 90.0, 64.0, 1200, False)
    assert (a["lat"], a["lon"], a["pos_t"], a["seen"]) == (0.10, -0.20, NOW0, NOW0)
    assert t.ac["a00002"]["ground"] and t.ac["a00002"]["lat"] == 0.2 and t.ac["a00002"]["gs"] == 12
    assert t.ac["a00003"]["flight"] == "TST9" and t.ac["a00003"]["alt"] == 1100
    assert t.ac["a00004"]["ground"] and t.malformed == 0 and t.msgs == 8


def test_partial_lines_across_reads():
    t = SbsTable()
    raw = (msg(3, "A00001", alt=5000, lat=0.1, lon=0.2) + "\n").encode()
    for i in range(0, len(raw), 7):
        t.feed(raw[i:i + 7], NOW0)
    assert t.ac["a00001"]["alt"] == 5000 and t.msgs == 1


def test_garbage_flood_is_counted_and_dropped():
    t = SbsTable()
    t.feed(b"\x00\xff\xfe garbage\nMSG,3\nMSG,9,1,1,A00001,1,d,t,d,t,,,,,,,,,,,,\nMSG,3,1,1,ZZZZZZ,1,d,t,d,t,,5,,,1,2,,,,,,\n"
           b"MSG,3,1,1,A00001,1,d,t,d,t,,notnum,,,,,,,,,,,\nSEL,x\nCLK\n", NOW0)
    t.feed(b"\n" * 1000 + b"x" * 100000, NOW0)
    assert t.ac == {} and t.malformed >= 4 and len(t._buf) <= _sbs.MAX_LINE


def test_line_length_cap_and_recovery():
    t = SbsTable()
    t.feed(b"MSG,1,1,1,A00001,1,d,t,d,t," + b"A" * 600, NOW0)  # too long, no newline yet
    t.feed(b"BBB\n" + (msg(1, "A00002", flight="TST2") + "\n").encode(), NOW0)
    assert list(t.ac) == ["a00002"] and t.malformed == 1
    t.feed((msg(1, "A00003", flight="X" * 600) + "\n").encode(), NOW0)  # complete but over 512 bytes
    assert "a00003" not in t.ac and t.malformed == 2


def test_table_cap(monkeypatch):
    monkeypatch.setattr(_sbs, "MAX_TABLE", 5)
    t = SbsTable()
    feed(t, [msg(1, f"B{i:05X}", flight="TST1") for i in range(9)])
    assert len(t.ac) == 5
    feed(t, [msg(1, "C00001", flight="TST2")], NOW0 + 100)  # the old ones expire, room again
    assert "c00001" in t.ac and len(t.ac) == 1


def test_expiry_with_injected_clock():
    t = SbsTable()
    feed(t, traffic())
    assert len(t.records(NOW0 + 29)) == 1 and t.records(NOW0 + 29)[0]["lat"] == 0.10
    assert t.records(NOW0 + 31)[0]["lat"] is None  # position gone after 30 s
    feed(t, [msg(4, "A00001", gs=400, trk=90)], NOW0 + 40)  # a message keeps the aircraft, not the position
    r = t.records(NOW0 + 90)
    assert len(r) == 1 and r[0]["lat"] is None
    assert t.records(NOW0 + 101) == []  # 60 s after the last message


def test_receive_time_not_line_time():
    t = SbsTable()
    feed(t, [msg(3, "A00001", alt=5000, lat=0.1, lon=0.2)], now=12345.0)
    assert t.ac["a00001"]["seen"] == 12345.0  # the line says 2030/01/02 03:04:05


# ---- plugin over TCP --------------------------------------------------------------------------------------------


@pytest.fixture
async def sbs(monkeypatch):
    monkeypatch.setattr(adsb_mod, "PUBLISH_EVERY", 0.05)
    f = FakeSbs()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def harnesses():
    hs = []
    yield hs
    for h in hs:
        await h.stop()


def make(hs, cfg, secrets=None, now=None):
    t = [NOW0]
    h = Harness(AdsbPlugin(now=now or (lambda: t[0])), cfg, secrets)
    h.clock = t
    hs.append(h)
    return h


async def test_sbs_input_publishes_aircraft(sbs, harnesses):
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic("A00001", "TST123", 0.10, -0.20), *traffic("A00002", "TST456", -0.3, 0.1, alt=12000))
    await h.until(lambda: h.snaps and h.last.facts["count"] == 2)
    f = h.last.facts
    assert f["kind"] == "adsb" and f["with_position"] == 2 and f["input"] == "sbs"
    names = f["names"].split("\n")
    assert names[0].startswith("a00001 TST123 ") and len(f["tracks"]) == 20
    e, n, alt, gs, trk = f["tracks"][:5]
    assert alt == 35000 and gs == 450 and trk == 90 and 0 < n < 20 and -25 < e < -20
    assert h.item("receiver/feed").detail.startswith("2 aircraft")
    assert sbs.received == b""  # read only
    assert "latitude" not in repr(f) and "lat" not in f


async def test_no_location_says_so(sbs, harnesses):
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.last.facts["count"] == 1)
    assert h.last.facts["no_home"] is True and h.last.facts["with_position"] == 0


async def test_publish_at_most_once_per_second(sbs, harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "PUBLISH_EVERY", 0.2)
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    for _ in range(40):  # a burst of messages
        await sbs.send(*traffic())
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.45)
    assert len(h.snaps) <= 4


async def test_rate_from_the_stream(sbs, harnesses):
    t = [NOW0]
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"}, now=lambda: t[0])
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps)
    t[0] += 2
    await sbs.send(*(traffic() * 5))  # 20 lines
    await h.until(lambda: "messages_per_s" in h.last.facts)
    await h.until(lambda: h.last.facts["messages_per_s"] >= 8)
    assert h.last.facts["rate_series"]


async def test_reconnect_after_drop_keeps_aircraft(sbs, harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "SILENCE_S", 0.5)  # a drop counts once no bytes came for this long
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.last.facts["count"] == 1)
    await sbs.drop()
    await h.until(lambda: any(s[0].value == "failed" for s in h.statuses))
    assert "closed" in h.statuses[-1][1] and "127.0.0.1" not in h.statuses[-1][1]
    await h.until(lambda: sbs.connections >= 2, timeout=6)
    await sbs.send(*traffic("A00009", "TST999"))
    await h.until(lambda: h.last.facts["count"] == 2)


async def test_silence_is_stale(sbs, harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "SILENCE_S", 0.3)
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps)
    await h.until(lambda: any("no data" in (s[1] or "") for s in h.statuses))
    n = len(h.snaps)
    await asyncio.sleep(0.3)
    assert len(h.snaps) == n  # nothing is published as fresh while the feed is stale


async def test_connected_but_silent_is_never_fresh(sbs, harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "SILENCE_S", 0.3)
    monkeypatch.setattr(adsb_mod, "PUBLISH_EVERY", 0.1)
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await h.until(lambda: any("no data" in (s[1] or "") for s in h.statuses))
    assert not h.snaps and sbs.received == b""


async def test_connection_refused_reports_and_retries(harnesses):
    s = FakeSbs()
    await s.start()
    port = s.port
    await s.stop()
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": port})
    h.start()
    await h.until(lambda: h.statuses)
    assert h.statuses[-1][0].value == "failed" and "cannot connect" in h.statuses[-1][1] and not h.snaps


async def test_expiry_in_plugin(sbs, harnesses):
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.last.facts["count"] == 1)
    h.clock[0] += 31
    await h.until(lambda: h.last.facts["count"] == 1 and h.last.facts["with_position"] == 0)
    h.clock[0] += 40
    await h.until(lambda: h.last.facts["count"] == 0)


async def test_hide_ground_and_emergency(sbs, harnesses):
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port, "hide_ground": True},
             {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(msg(3, "A00001", alt=3000, lat=0.1, lon=0.1), msg(6, "A00001", alt=3000, sq=7700, ground=0),
                   msg(1, "A00001", flight="TST77"), msg(2, "A00002", lat=0.0, lon=0.01, ground=-1))
    await h.until(lambda: h.snaps and h.last.facts["count"] == 1)
    assert h.item("emergency/a00001") is not None


# ---- fr24_receiver ----------------------------------------------------------------------------------------------


def test_options_validate():
    validate_options(AdsbPlugin, {"input": "sbs", "host": "192.0.2.10"})
    validate_options(AdsbPlugin, {"input": "sbs", "host": "192.0.2.10", "port": 30003})
    validate_options(AdsbPlugin, {"input": "fr24_receiver", "url": "http://192.0.2.10", "stream_port": 0})
    validate_options(AdsbPlugin, {"url": "http://192.0.2.10"})
    import jsonschema
    for bad in ({"input": "sbs", "host": "x", "port": 0},
                {"input": "fr24_receiver", "url": "http://x", "stream_port": 70000}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdsbPlugin, bad)


def test_stream_target():
    t = AdsbPlugin._stream_target
    for bad in ({"input": "sbs"}, {"input": "fr24_receiver"}):
        with pytest.raises(ValueError, match="needs a host"):
            t(bad)
    assert t({"input": "sbs", "host": "192.0.2.10"}) == ("192.0.2.10", 30003)
    assert t({"input": "fr24_receiver", "url": "http://192.0.2.10:8080/"}) == ("192.0.2.10", 30003)
    assert t({"input": "fr24_receiver", "url": "http://192.0.2.10", "stream_port": 30004}) == ("192.0.2.10", 30004)
    assert t({"input": "fr24_receiver", "url": "http://192.0.2.10", "stream_port": 0}) is None
    assert t({"url": "http://192.0.2.10"}) is None


@pytest.fixture
async def box():
    f = FakeFr24()
    await f.start()
    yield f
    await f.stop()


async def test_fr24_stream_only_without_password(sbs, box, harnesses):
    h = make(harnesses, {"input": "fr24_receiver", "url": box.url.replace("localhost", "127.0.0.1"),
                         "stream_port": sbs.port}, {"location": "0,0"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.last.facts["count"] == 1)
    assert "feeding" not in h.last.facts and h.item("feeder/fr24") is None and h.item("receiver/gps") is None


async def test_fr24_stream_with_status_and_gps(sbs, box, harnesses):
    h = make(harnesses, {"input": "fr24_receiver", "url": box.url.replace("localhost", "127.0.0.1"),
                         "stream_port": sbs.port, "username": USER}, {"password": PASSWORD})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.last.facts.get("feeding") == "YES" and h.last.facts["with_position"] == 1)
    f = h.last.facts
    assert f["input"] == "fr24_receiver" and h.item("feeder/fr24").severity.name == "OK"
    assert "temperature_c" in f and f["satellites"] == 9
    assert str(GPS_LAT) not in repr(f) and str(GPS_LON) not in repr(f)


async def test_fr24_wrong_password_keeps_stream(sbs, box, harnesses):
    h = make(harnesses, {"input": "fr24_receiver", "url": box.url.replace("localhost", "127.0.0.1"),
                         "stream_port": sbs.port, "username": USER}, {"password": "wrong"})
    h.start()
    await h.until(lambda: sbs.writers)
    await sbs.send(*traffic())
    await h.until(lambda: h.snaps and h.item("receiver/login") is not None)
    assert "wrong" not in h.item("receiver/login").detail and h.last.facts["count"] == 1


# ---- Test button ------------------------------------------------------------------------------------------------


async def test_test_button(sbs, harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "TEST_READ_S", 0.5)
    sbs.on_connect = [("".join(l + "\n" for l in traffic()) + "".join(l + "\n" for l in traffic("A00002"))).encode()]
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": sbs.port})
    out = await h.plugin.test(h.ctx)
    assert out.startswith("SBS stream: 2 aircraft, ") and "msg/s" in out


async def test_test_button_errors(harnesses, monkeypatch):
    monkeypatch.setattr(adsb_mod, "TEST_READ_S", 0.3)
    s = FakeSbs()
    await s.start()  # accepts but sends nothing
    h = make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": s.port})
    with pytest.raises(ConnectionError, match="no data"):
        await h.plugin.test(h.ctx)
    port = s.port
    await s.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await make(harnesses, {"input": "sbs", "host": "127.0.0.1", "port": port}).plugin.test(h.ctx)


async def test_missing_url_is_a_clear_error(harnesses):
    h = make(harnesses, {"input": "aircraft_json"})
    with pytest.raises(ValueError, match="'url' option is required"):
        await h.plugin.poll(h.ctx)


def test_fr24_url_with_the_stream_port_still_reaches_the_web_page():
    """Owner typed http://box:30003 as the URL: the stream host is the same, the status pages stay on port 80."""
    from ttywall.plugins.adsb import AdsbPlugin
    cfg = {"input": "fr24_receiver", "url": "http://192.0.2.10:30003"}
    assert AdsbPlugin._fr24_base(cfg) == "http://192.0.2.10"
    assert AdsbPlugin._stream_target(cfg) == ("192.0.2.10", 30003)
    assert AdsbPlugin._fr24_base({"input": "fr24_receiver", "url": "http://192.0.2.10:8080/fr24/"}) == "http://192.0.2.10:8080/fr24"
