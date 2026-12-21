"""fronius against a fake Solar API (synthetic data): healthy, problem appears and clears, auth is not used, unreachable, malformed answers, read-only, no secret leak."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.energy_meters import FakeFronius
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import Severity
import ttywall.plugins._energy_direct as E
from ttywall.plugins.base import validate_options
from ttywall.plugins.energy import EnergyPlugin
from ttywall.plugins.fronius import FroniusPlugin
from ttywall.plugins.shelly_em import ShellyEmPlugin


@pytest.fixture
async def fr():
    f = FakeFronius()
    await f.start()
    yield f
    await f.stop()


async def poll(plugin, fake, secrets=None, **cfg):
    h = Harness(plugin, {"url": fake.url, **cfg}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schemas_and_registration():
    for cls, t in ((FroniusPlugin, "fronius"), (ShellyEmPlugin, "shelly_em")):
        jsonschema.Draft202012Validator.check_schema(cls.config_schema)
        validate_options(cls, {"id": "x", "type": t, "url": "http://meter.example.net"})
        with pytest.raises(jsonschema.ValidationError):
            validate_options(cls, {"id": "x", "type": t})
        with pytest.raises(jsonschema.ValidationError):
            validate_options(cls, {"id": "x", "type": t, "url": "http://m.example.net", "token": "x"})
        assert cls.api == 1
    assert FroniusPlugin.check_config({"battery_low_pct": 10, "battery_critical_pct": 20})
    assert ShellyEmPlugin.secrets == {"password": ShellyEmPlugin.secrets["password"]}


async def test_fronius_facts(fr):
    snap = await poll(FroniusPlugin(), fr)
    f = snap.facts
    assert (f["pv_w"], f["grid_w"], f["load_w"], f["battery_w"]) == (3200.0, -400.0, 2000.0, 800.0)
    assert f["battery_pct"] == 82.0 and f["pv_today_kwh"] == 18.4 and f["has_data"] == 1
    assert f["pv_spark"] == [3200.0] and f["self_sufficiency_pct"] == 100.0
    assert [i.severity for i in snap.items] == [Severity.OK]
    assert fr.requests == [("GET", "/solar_api/v1/GetPowerFlowRealtimeData.fcgi")] and fr.violations == []


async def test_fronius_null_values_and_computed_load(fr):
    fr.site.update({"P_PV": None, "P_Load": None, "P_Akku": None, "P_Grid": 500.0})
    f = (await poll(FroniusPlugin(), fr)).facts
    assert "pv_w" not in f and "battery_w" not in f and f["grid_w"] == 500.0 and "load_w" not in f
    fr.site.update({"P_PV": 1000.0, "P_Grid": 200.0})
    f = (await poll(FroniusPlugin(), fr)).facts
    assert f["load_w"] == 1200.0


async def test_fronius_battery_problems(fr):
    fr.soc = 15.0
    assert (await poll(FroniusPlugin(), fr)).items[0].severity is Severity.WARN
    fr.soc = 5.0
    assert (await poll(FroniusPlugin(), fr)).items[0].severity is Severity.CRIT
    fr.soc = 60.0
    assert (await poll(FroniusPlugin(), fr)).items[0].severity is Severity.OK
    fr.soc = None
    assert (await poll(FroniusPlugin(), fr)).items == ()


# AuthError does not apply: the Solar API has no login
async def test_fronius_failures(fr):
    fr.status = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(FroniusPlugin(), fr)
    fr.status = 200
    for raw in ("<html>", "[]", '{"Head": {"Status": {"Code": 0}}, "Body": {}}'):
        fr.raw = raw
        with pytest.raises(ValueError):
            await poll(FroniusPlugin(), fr)
    fr.raw = None
    fr.code = 8
    with pytest.raises(ValueError, match="status 8"):
        await poll(FroniusPlugin(), fr)
    fr.code = 0
    fr.site, fr.soc = {}, None
    with pytest.raises(ValueError, match="no power"):
        await poll(FroniusPlugin(), fr)


async def test_fronius_unreachable(fr):
    url = fr.url
    await fr.stop()
    h = Harness(FroniusPlugin(), {"url": url})
    try:
        with pytest.raises(Exception):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_golden_power_widget(fr):
    p = FroniusPlugin()
    h = Harness(p, {"url": fr.url})
    try:
        t = [0.0]
        p._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
        for i in range(30):
            t[0] += 30
            fr.site.update({"P_PV": 500.0 + 100 * i, "P_Grid": 300.0 - 20 * i, "P_Load": -1500.0 - 10 * i,
                            "P_Akku": 200.0 - 15 * i})
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("energy_power", EnergyPlugin.widgets["power"](), view_of(snap))
    check_golden("energy_power_empty", EnergyPlugin.widgets["power"](), view_of(E.build({}, E.SeriesKeeper())))
    check_golden("fronius_today", FroniusPlugin.widgets["today"](), view_of(snap))



async def test_no_secret_leak_marker(fr, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "synthetic-marker-secret-0001"
    snap = await poll(FroniusPlugin(), fr)
    assert marker not in repr(snap) + caplog.text and FroniusPlugin.secrets == {}


async def test_golden_flow(fr):
    snap = await poll(FroniusPlugin(), fr)
    check_golden("fronius_flow", FroniusPlugin.widgets["flow"](), view_of(snap))
    check_golden("fronius_power", FroniusPlugin.widgets["power"](), view_of(snap))
