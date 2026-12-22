"""victron against a fake GX (Modbus TCP, synthetic registers): healthy, each problem appears and clears, failures, and
nothing but "read holding registers" can be sent. Modbus TCP has no login, so there is no AuthError (auth_failed) case."""

from __future__ import annotations

import inspect
import logging
import struct

import jsonschema
import pytest

from tests.plugins.fakes.energy_wire import FakeGx
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import Severity
import ttywall.plugins._energy_direct as E
import ttywall.plugins._modbus as modbus
import ttywall.plugins.victron as victron
from ttywall.plugins.base import validate_options
from ttywall.plugins.victron import VictronPlugin


@pytest.fixture
async def gx():
    f = FakeGx()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, plugin=None, **cfg):
    plugin = plugin or VictronPlugin()
    h = Harness(plugin, {"host": "127.0.0.1", "port": fake.port, **cfg})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def items(snap):
    return {i.key: i for i in snap.items}


def test_schema_and_registration():
    jsonschema.Draft202012Validator.check_schema(VictronPlugin.config_schema)
    validate_options(VictronPlugin, {"id": "x", "type": "victron", "host": "gx.example.net"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(VictronPlugin, {"id": "x", "type": "victron"})
    assert VictronPlugin.check_config({"battery_low_pct": 10, "battery_critical_pct": 20})


async def test_healthy(gx):
    snap = await poll(gx)
    f = snap.facts
    assert f["pv_w"] == 2000.0 and f["load_w"] == 900.0 and f["grid_w"] == -600.0
    assert f["battery_w"] == 500.0 and f["battery_pct"] == 64.0 and f["grid_ok"] == 1
    assert all(i.severity is Severity.OK for i in snap.items)


async def test_only_read_requests_can_be_sent(gx):
    await poll(gx)
    assert len(gx.frames) == 2
    for frame in gx.frames:
        assert len(frame) == 12 and frame[7] == 3 and frame[6] == 100
    assert bytes(gx.received) == b"".join(gx.frames) and gx.violations == []  # nothing else went over the wire
    # the function code is not a parameter, and there is one place that writes to the socket
    for unit, address, count in ((0, 0, 1), (255, 0xFFFF, 125), (100, 808, 19)):
        assert modbus.request(7, unit, address, count)[7] == 3
    assert list(inspect.signature(modbus.request).parameters) == ["tid", "unit", "address", "count"]
    for args in ((256, 0, 1), (1, 0x10000, 1), (1, 0, 0), (1, 0, 126)):
        with pytest.raises(ValueError):
            modbus.request(1, *args)
    assert inspect.getsource(modbus).count(".write(") == 1
    assert "_w.write(request(" in inspect.getsource(modbus)
    assert ".write(" not in inspect.getsource(victron)


async def test_no_host_leak_in_errors_or_logs(gx, caplog):
    caplog.set_level(logging.DEBUG)
    gx.exception = 4
    with pytest.raises(ValueError) as error:
        await poll(gx)
    assert "127.0.0.1" not in str(error.value) + caplog.text


# each problem appears and clears
async def test_battery_problems_appear_and_clear(gx):
    gx.set(soc=15)
    assert items(await poll(gx))["battery"].severity is Severity.WARN
    gx.set(soc=5)
    assert items(await poll(gx))["battery"].severity is Severity.CRIT
    gx.set(soc=80)
    assert items(await poll(gx))["battery"].severity is Severity.OK


async def test_no_battery_is_not_an_empty_one(gx):
    gx.regs.update({840: 0, 842: 0, 843: 0})
    snap = await poll(gx)
    assert "battery" not in items(snap) and "battery_pct" not in snap.facts and "battery_w" not in snap.facts


async def test_grid_lost_appears_and_clears(gx):
    gx.regs[826] = 240
    snap = await poll(gx)
    assert items(snap)["grid"].severity is Severity.CRIT and snap.facts["grid_ok"] == 0
    assert "grid_ok" not in (await poll(gx, grid_alarm=False)).facts
    gx.regs[826] = 2
    snap = await poll(gx)
    assert "grid" not in items(snap) and snap.facts["mode"] == "generator"
    gx.regs[826] = 1
    assert items(await poll(gx))["grid"].severity is Severity.OK


async def test_missing_values(gx):
    gx.regs.update({808: 0xFFFF, 820: 0x7FFF, 821: 0x7FFF, 822: 0x7FFF, 843: 0xFFFF})
    f = (await poll(gx)).facts
    assert f["pv_w"] == 2000.0 and "grid_w" not in f and "battery_pct" not in f
    gx.regs.update({a: 0xFFFF for a in [*range(808, 820), 850]})
    gx.regs[840] = 0
    with pytest.raises(ValueError, match="no power values"):
        await poll(gx)


async def test_small_negative_power_does_not_wrap_around(gx):
    gx.regs.update({808: 0x10000 - 3, 811: 0, 812: 0, 850: 0, 818: 0x10000 - 12})
    f = (await poll(gx)).facts
    assert f["pv_w"] == 0.0 and f["load_w"] == 900.0


async def test_failures_and_recovery(gx, monkeypatch):
    gx.exception = 2
    with pytest.raises(ValueError, match="exception 2"):
        await poll(gx)
    gx.exception = 0
    with pytest.raises(ValueError, match="exception 10"):
        await poll(gx, unit=1)
    for raw in (b"HTTP/1.1 400\r\n\r\n", struct.pack(">HHHBBB", 1, 0, 3, 100, 3, 0)):
        gx.raw = raw
        with pytest.raises(ValueError):
            await poll(gx)
    gx.raw = b"\x00\x01"
    with pytest.raises(ConnectionError, match="closed"):
        await poll(gx)
    gx.raw = None
    assert (await poll(gx)).facts["has_data"] == 1
    await gx.stop()
    with pytest.raises(ConnectionError, match="cannot connect"):
        await poll(gx)


async def test_golden(gx):
    plugin = VictronPlugin()
    t = [0.0]
    plugin._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    for i in range(20):
        t[0] += 30
        gx.set(pv_ac=500 + 60 * i)
        snap = await poll(gx, plugin)
    check_golden("victron_power", VictronPlugin.widgets["power"](), view_of(snap))
    check_golden("victron_flow", VictronPlugin.widgets["flow"](), view_of(snap))
    check_golden("victron_today", VictronPlugin.widgets["today"](), view_of(snap))
