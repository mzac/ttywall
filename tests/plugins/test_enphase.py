"""enphase against a fake gateway (synthetic data): healthy, meter vs inverters, auth_failed, unreachable, malformed answers, read-only, no secret leak."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.energy_meters import FakeEnphase
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError
import ttywall.plugins._energy_direct as E
from ttywall.plugins.base import validate_options
from ttywall.plugins.enphase import EnphasePlugin


@pytest.fixture
async def en():
    f = FakeEnphase()
    await f.start()
    yield f
    await f.stop()


async def poll(plugin, fake, secrets=None, **cfg):
    h = Harness(plugin, {"url": fake.url, **cfg}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_registration():
    jsonschema.Draft202012Validator.check_schema(EnphasePlugin.config_schema)
    validate_options(EnphasePlugin, {"id": "x", "type": "enphase", "url": "https://envoy.example.net"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(EnphasePlugin, {"id": "x", "type": "enphase"})


async def test_healthy_meter_and_inverters(en):
    f = (await poll(EnphasePlugin(), en)).facts
    assert f["pv_w"] == 2400.0 and f["load_w"] == 900.0 and f["grid_w"] == -1500.0
    assert f["pv_today_kwh"] == 11.2 and f["load_today_kwh"] == 8.4 and f["pv_spark"] == [2400.0]
    en.ct = False  # no consumption CT clamps: the listed consumption figures are ignored
    f = (await poll(EnphasePlugin(), en)).facts
    assert f["pv_w"] == 2400.0 and f.get("load_w") is None and f.get("grid_w") is None
    en.ct = True
    en.eim = False  # no meter: the microinverters' sum
    assert (await poll(EnphasePlugin(), en)).facts["pv_w"] == 2350.0
    en.pv = -3.0  # night
    assert (await poll(EnphasePlugin(), en)).facts["pv_w"] == 0.0
    assert ("GET", "/production.json?details=1") in en.requests and en.violations == []


async def test_token(en):
    en.token = "synthetic-envoy-token-0001"
    with pytest.raises(AuthError):
        await poll(EnphasePlugin(), en)
    with pytest.raises(AuthError):
        await poll(EnphasePlugin(), en, {"token": "wrong"})
    snap = await poll(EnphasePlugin(), en, {"token": en.token})
    assert snap.facts["pv_w"] == 2400.0 and en.token not in repr(snap.facts)


# problem appears and clears: no thresholds, the source fails and recovers (below)
async def test_failures_and_recovery(en):
    en.status = 500
    with pytest.raises(ConnectionError):
        await poll(EnphasePlugin(), en)
    en.status = 200
    for raw in ("nope", "{}", '{"production": [{"type": "eim", "wNow": "x"}]}', "[]"):
        en.raw = raw
        with pytest.raises(ValueError):
            await poll(EnphasePlugin(), en)
    en.raw = None
    assert (await poll(EnphasePlugin(), en)).facts["has_data"] == 1


async def test_no_secret_leak_marker(en, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "synthetic-marker-secret-0003"
    en.token = marker
    snap = await poll(EnphasePlugin(), en, {"token": marker})
    assert marker not in repr(snap) + caplog.text and en.violations == []


async def test_golden_power(en):
    p = EnphasePlugin()
    h = Harness(p, {"url": en.url})
    t = [0.0]
    p._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    try:
        for i in range(30):
            t[0] += 30
            en.pv = 500.0 + 60 * i
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("enphase_power", EnphasePlugin.widgets["power"](), view_of(snap))
    check_golden("enphase_flow", EnphasePlugin.widgets["flow"](), view_of(snap))
    check_golden("enphase_today", EnphasePlugin.widgets["today"](), view_of(snap))
