"""shelly_em against a fake meter (synthetic data): grid and solar roles, auth_failed on a wrong password, unreachable, malformed answers, read-only, no secret leak."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.energy_meters import FakeShelly
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError
import ttywall.plugins._energy_direct as E
from ttywall.plugins.base import validate_options
from ttywall.plugins.shelly_em import ShellyEmPlugin


@pytest.fixture
async def sh():
    f = FakeShelly()
    await f.start()
    yield f
    await f.stop()


async def poll(plugin, fake, secrets=None, **cfg):
    h = Harness(plugin, {"url": fake.url, **cfg}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_shelly_gen2_grid_and_pv(sh):
    f = (await poll(ShellyEmPlugin(), sh)).facts
    assert f["grid_w"] == 1250.5 and "pv_w" not in f and f["grid_spark"] == [1250.5]
    f = (await poll(ShellyEmPlugin(), sh, role="pv", invert=True)).facts
    assert f["pv_w"] == -1250.5 and "grid_w" not in f
    f = (await poll(ShellyEmPlugin(), sh, model="em1")).facts
    assert f["grid_w"] == 1250.5
    assert ("GET", "/rpc/EM.GetStatus?id=0") in sh.requests and ("GET", "/rpc/EM1.GetStatus?id=0") in sh.requests
    assert sh.violations == []


# problem appears and clears: a meter has no thresholds, the source fails and recovers (below)
async def test_shelly_gen1_basic_login(sh):
    sh.password = "synthetic-shelly-pw-0001"
    with pytest.raises(AuthError):
        await poll(ShellyEmPlugin(), sh, generation="1")
    with pytest.raises(AuthError):
        await poll(ShellyEmPlugin(), sh, {"password": "wrong"}, generation="1")
    snap = await poll(ShellyEmPlugin(), sh, {"password": sh.password}, generation="1")
    assert snap.facts["grid_w"] == 1250.5
    assert sh.password not in repr(snap.facts) and sh.violations == []


async def test_shelly_failures(sh):
    sh.status = 500
    with pytest.raises(ConnectionError):
        await poll(ShellyEmPlugin(), sh)
    sh.status = 200
    for raw in ("nope", "{}", '{"total_act_power": "x"}', '{"total_act_power": null}'):
        sh.raw = raw
        with pytest.raises(ValueError):
            await poll(ShellyEmPlugin(), sh)


async def test_no_secret_leak_marker(sh, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "synthetic-marker-secret-0002"
    sh.password = marker
    snap = await poll(ShellyEmPlugin(), sh, {"password": marker}, generation="1")
    assert marker not in repr(snap) + caplog.text and sh.violations == []


async def test_golden_power(sh):
    p = ShellyEmPlugin()
    h = Harness(p, {"url": sh.url})
    t = [0.0]
    p._keeper = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    try:
        for i in range(30):
            t[0] += 30
            sh.power = 800.0 + 40 * i
            snap = await p.poll(h.ctx)
    finally:
        await h.sessions.close()
    check_golden("shelly_em_power", ShellyEmPlugin.widgets["power"](), view_of(snap))


async def test_shelly_gen1_single_channel(sh):
    # model em sums the phases (3EM); em1 reads the one channel picked (EM with two independent clamps)
    assert (await poll(ShellyEmPlugin(), sh, generation="1")).facts["grid_w"] == 1250.5
    assert (await poll(ShellyEmPlugin(), sh, generation="1", model="em1", channel=1)).facts["grid_w"] == 625.2
    with pytest.raises(ValueError):
        await poll(ShellyEmPlugin(), sh, generation="1", model="em1", channel=5)
