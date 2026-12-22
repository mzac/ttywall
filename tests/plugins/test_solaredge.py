"""solaredge against a fake inverter (Modbus TCP, synthetic SunSpec registers): healthy, scale factors, "not
implemented", night, the fault appears and clears, meters, today, failures, and nothing but "read holding registers"
can be sent. Modbus TCP has no login, so there is no AuthError (auth_failed) case."""

from __future__ import annotations

import inspect
import logging
import struct

import jsonschema
import pytest

from tests.plugins.fakes.energy_wire import FakeSolarEdge
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import Severity
import ttywall.plugins._energy_direct as E
import ttywall.plugins.solaredge as solaredge
from ttywall.plugins.base import validate_options
from ttywall.plugins.solaredge import SolarEdgePlugin


@pytest.fixture
async def se():
    f = FakeSolarEdge()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, plugin=None, **cfg):
    plugin = plugin or SolarEdgePlugin()
    h = Harness(plugin, {"host": "127.0.0.1", "port": fake.port, **cfg})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def items(snap):
    return {i.key: i for i in snap.items}


def test_schema_and_registration():
    jsonschema.Draft202012Validator.check_schema(SolarEdgePlugin.config_schema)
    validate_options(SolarEdgePlugin, {"id": "x", "type": "solaredge", "host": "inverter.example.net"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(SolarEdgePlugin, {"id": "x", "type": "solaredge"})


async def test_healthy(se):
    snap = await poll(se)
    f = snap.facts
    assert f["pv_w"] == 3000.0 and f["grid_w"] == -1200.0 and f["load_w"] == 1800.0   # the meter counts export as +
    assert f["has_data"] == 1 and f["source_type"] == "solaredge" and "battery_w" not in f and "mode" not in f
    assert items(snap)["inverter"].severity is Severity.OK


async def test_only_read_requests_are_sent(se):
    await poll(se)
    assert se.frames and all(len(x) == 12 and x[7] == 3 and x[6] == 1 for x in se.frames)
    assert bytes(se.received) == b"".join(se.frames) and se.violations == []
    assert ".write(" not in inspect.getsource(solaredge)


async def test_scale_factors(se):
    se.ac, se.sf = 31234, -1
    assert (await poll(se)).facts["pv_w"] == 3123.4
    se.ac, se.sf = 345, 1
    assert (await poll(se)).facts["pv_w"] == 3450.0


async def test_not_implemented_values(se):
    se.ac = 0x8000
    f = (await poll(se)).facts
    assert "pv_w" not in f and "load_w" not in f and f["grid_w"] == -1200.0
    se.ac, se.sf = 3000, 0x8000                       # no scale factor, no value
    assert "pv_w" not in (await poll(se)).facts
    se.sf, se.grid, se.status = 0, -0x8000, 0xFFFF
    snap = await poll(se)
    assert "grid_w" not in snap.facts and "inverter" not in items(snap)
    se.ac = 0x8000
    with pytest.raises(ValueError, match="no power values"):
        await poll(se)


async def test_night_is_no_alarm(se):
    for status, ac in ((2, 0x8000), (2, -12), (1, 0x8000)):
        se.status, se.ac, se.grid = status, ac, -400
        snap = await poll(se)
        assert snap.facts["pv_w"] == 0.0 and snap.facts["load_w"] == 400.0
        assert snap.facts["mode"] == ("sleeping" if status == 2 else "off")
        assert all(i.severity is Severity.OK for i in snap.items)
    se.meters = []
    f = (await poll(se)).facts
    assert f["pv_w"] == 0.0 and "grid_w" not in f


async def test_battery_charging_from_the_grid_is_not_house_power(se):
    se.ac, se.grid = -2000, -2600
    f = (await poll(se)).facts
    assert f["pv_w"] == 0.0 and f["grid_w"] == 2600.0 and f["load_w"] == 600.0


async def test_fault_appears_and_clears(se):
    se.status, se.vendor = 7, 18
    item = items(await poll(se))["inverter"]
    assert item.severity is Severity.WARN and "18" in item.detail
    assert items(await poll(se, severity={"inverter_fault": "crit"}))["inverter"].severity is Severity.CRIT
    se.ac, se.meters = 0x8000, []                     # no power value at all: the fault still shows
    snap = await poll(se)
    assert items(snap)["inverter"].severity is Severity.WARN and "pv_w" not in snap.facts
    se.status, se.vendor, se.ac = 4, 0, 3000
    assert items(await poll(se))["inverter"].severity is Severity.OK


@pytest.mark.parametrize("synergy", [0, 2, 3])
async def test_meter_behind_the_synergy_block_and_other_meters(se, synergy):
    se.synergy, se.meters = synergy, ["Production", "Consumption", "Export+Import"]
    assert (await poll(se)).facts["grid_w"] == -1200.0


async def test_no_grid_meter(se):
    for meters in ([], ["Production"]):
        se.meters = meters
        f = (await poll(se)).facts
        assert f["pv_w"] == 3000.0 and "grid_w" not in f and "load_w" not in f


async def test_today_from_the_lifetime_counters(se):
    plugin = SolarEdgePlugin()
    now = [1_800_000_000.0]
    plugin._clock = lambda: now[0]
    plugin._day.now = lambda: now[0]
    h = Harness(plugin, {"host": "127.0.0.1", "port": se.port})
    try:
        assert "pv_today_kwh" not in (await plugin.poll(h.ctx)).facts  # started during the day: not known
        for _ in range(200):                                            # poll across midnight
            now[0] += 600
            f = (await plugin.poll(h.ctx)).facts
            if "pv_today_kwh" in f:
                break
        assert f["pv_today_kwh"] == 0.0
        se.lifetime += 4000
        se.exported += 3000
        se.imported += 1000
        now[0] += 60
        f = (await plugin.poll(h.ctx)).facts
    finally:
        await h.sessions.close()
    assert f["pv_today_kwh"] == 4.0 and f["export_today_kwh"] == 3.0 and f["import_today_kwh"] == 1.0
    assert f["load_today_kwh"] == 2.0 and f["self_sufficiency_pct"] == 50.0


async def test_no_host_leak_in_errors_or_logs(se, caplog):
    caplog.set_level(logging.DEBUG)
    se.exception = 4
    with pytest.raises(ValueError) as error:
        await poll(se)
    assert "127.0.0.1" not in str(error.value) + caplog.text


async def test_failures_and_recovery(se):
    for code in (4, 6):                               # not "no such register": a failure, not "no meter"
        se.exception = code
        with pytest.raises(ValueError, match=f"exception {code}"):
            await poll(se)
    se.exception = 0
    with pytest.raises(ValueError, match="exception 10"):
        await poll(se, unit=2)
    for raw in (b"HTTP/1.1 400\r\n\r\n", struct.pack(">HHHBBB", 1, 0, 3, 1, 3, 0)):
        se.raw = raw
        with pytest.raises(ValueError):
            await poll(se)
    se.raw = b"\x00\x01"
    with pytest.raises(ConnectionError, match="closed"):
        await poll(se)
    se.raw = None
    assert (await poll(se)).facts["has_data"] == 1
    await se.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await poll(se)


async def test_connection_test(se):
    plugin = SolarEdgePlugin()
    h = Harness(plugin, {"host": "127.0.0.1", "port": se.port})
    try:
        assert "with a grid meter" in await plugin.test(h.ctx)
        se.meters, se.status = [], 2
        assert await plugin.test(h.ctx) == "reading the inverter (sleeping), no export/import meter"
    finally:
        await h.sessions.close()


async def test_golden(se):
    plugin = SolarEdgePlugin()
    t = [0.0]
    plugin._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    for i in range(20):
        t[0] += 30
        se.ac = 500 + 120 * i
        snap = await poll(se, plugin)
    check_golden("solaredge_power", SolarEdgePlugin.widgets["power"](), view_of(snap))
    check_golden("solaredge_flow", SolarEdgePlugin.widgets["flow"](), view_of(snap))
    check_golden("solaredge_today", SolarEdgePlugin.widgets["today"](), view_of(snap))
