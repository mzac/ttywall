"""p1 against a fake serial-to-network bridge (synthetic telegrams): healthy, today's counting, checksums, failures,
nothing sent, no meter serial number published.
The meter has no login, so there is no AuthError (auth_failed) case."""

from __future__ import annotations

import inspect
import logging

import jsonschema
import pytest

from tests.plugins.fakes.energy_wire import FakeP1
from tests.plugins.harness import Harness, check_golden, view_of
import ttywall.plugins._energy_direct as E
import ttywall.plugins.p1 as p1
from ttywall.plugins.base import validate_options
from ttywall.plugins.p1 import P1Plugin


@pytest.fixture
async def meter():
    f = FakeP1()
    await f.start()
    yield f
    await f.stop()


def harness(plugin, fake):
    return Harness(plugin, {"host": "127.0.0.1", "port": fake.port})


async def poll(plugin, fake):
    h = harness(plugin, fake)
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_registration():
    jsonschema.Draft202012Validator.check_schema(P1Plugin.config_schema)
    validate_options(P1Plugin, {"id": "x", "type": "p1", "host": "p1.example.net", "port": 2000})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(P1Plugin, {"id": "x", "type": "p1", "host": "p1.example.net"})


def test_checksum_reference_value():
    assert p1.crc16(b"123456789") == 0xBB3D  # CRC-16/ARC check value


def test_slow_meter_does_not_turn_stale():
    # a DSMR 4 telegram comes every 10 s and the first may be cut: a poll takes up to 20 s; stale after 3 intervals
    assert P1Plugin.default_interval + 20 < 3 * P1Plugin.default_interval


async def test_healthy_and_nothing_sent(meter):
    snap = await poll(P1Plugin(), meter)
    f = snap.facts
    assert f["grid_w"] == 450.0 and f["grid_kw"] == 0.45 and "pv_w" not in f and "load_w" not in f
    assert "import_today_kwh" not in f and f["grid_spark"] == [450.0] and f["source_type"] == "p1"
    assert "53594E5448" not in repr(snap) and "synthetic-meter" not in repr(snap)
    meter.used_kw, meter.returned_kw = 0.0, 1.5
    assert (await poll(P1Plugin(), meter)).facts["grid_w"] == -1500.0
    assert meter.violations == [] and meter.connections == 2
    source = inspect.getsource(p1)
    assert ".write(" not in source and ".drain(" not in source and "sendto" not in source


async def test_today_across_midnight_and_restart(meter):
    now = [1000.0]
    plugin = P1Plugin()
    plugin._clock = lambda: now[0]
    h = harness(plugin, meter)
    try:
        meter.stamp = "261222235950W"
        assert "import_today_kwh" not in (await plugin.poll(h.ctx)).facts  # started during the day: not known
        now[0] += 20
        meter.stamp, meter.imp[0], meter.exp[1] = "261223000010W", 1000.5, 500.25
        f = (await plugin.poll(h.ctx)).facts
        assert f["import_today_kwh"] == 0.5 and f["export_today_kwh"] == 0.25
        now[0] += 100
        meter.imp[1] = 2002.0
        assert (await plugin.poll(h.ctx)).facts["import_today_kwh"] == 2.5
        again = P1Plugin()
        again._clock = lambda: now[0]
        assert (await again.poll(h.ctx)).facts["import_today_kwh"] == 2.5
        now[0] += 3 * 86400  # a long gap: the start of that day is not known
        meter.stamp = "261226100000W"
        assert "import_today_kwh" not in (await again.poll(h.ctx)).facts
    finally:
        await h.sessions.close()


async def test_old_meter_without_checksum_and_date(meter):
    meter.no_crc = True
    meter.partial = False
    meter.raw = b"/XYZ\\old\r\n\r\n1-0:1.7.0(00.200*kW)\r\n1-0:2.7.0(00.000*kW)\r\n!\r\n"
    assert (await poll(P1Plugin(), meter)).facts["grid_w"] == 200.0


async def test_no_leak_of_meter_serial_or_host(meter, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(P1Plugin(), meter)
    meter.bad_crc = True
    with pytest.raises(ValueError) as error:
        await poll(P1Plugin(), meter)
    text = repr(snap) + str(error.value) + caplog.text
    assert "53594E5448" not in text and "127.0.0.1" not in str(error.value)


# no threshold problems, so no "problem appears and clears": the source fails and recovers
async def test_failures_and_recovery(meter, monkeypatch):
    monkeypatch.setattr(p1, "TIMEOUT_S", 0.5)
    meter.bad_crc = True
    with pytest.raises(ValueError, match="checksum"):
        await poll(P1Plugin(), meter)
    meter.bad_crc, meter.no_crc = False, True  # a DSMR 5 telegram must carry one
    with pytest.raises(ValueError, match="checksum"):
        await poll(P1Plugin(), meter)
    meter.no_crc, meter.partial = False, False
    meter.raw = b"nonsense" * 100
    with pytest.raises(ConnectionError, match="no complete telegram"):
        await poll(P1Plugin(), meter)
    meter.raw = b"/XYZ\\empty\r\n\r\n!\r\n"
    with pytest.raises(ValueError, match="no power values"):
        await poll(P1Plugin(), meter)
    meter.raw, meter.close_early = None, True
    with pytest.raises(ConnectionError):
        await poll(P1Plugin(), meter)
    meter.close_early = False
    assert (await poll(P1Plugin(), meter)).facts["has_data"] == 1
    port = meter.port
    await meter.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await poll(P1Plugin(), type("M", (), {"port": port})())


async def test_golden(meter):
    plugin = P1Plugin()
    t = [0.0]
    plugin._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    plugin._clock = lambda: t[0]
    h = harness(plugin, meter)
    try:
        meter.stamp = "261221235959W"
        await plugin.poll(h.ctx)
        meter.stamp = "261222000009W"
        for i in range(20):
            t[0] += 30
            meter.used_kw = 0.2 + 0.05 * i
            meter.imp[0] = 1000.0 + 0.2 * i
            snap = await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("p1_power", P1Plugin.widgets["power"](), view_of(snap))
    check_golden("p1_flow", P1Plugin.widgets["flow"](), view_of(snap))
    check_golden("p1_today", P1Plugin.widgets["today"](), view_of(snap))
