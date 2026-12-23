"""shelly_em against a fake meter (synthetic data): grid and solar roles, auth_failed on a wrong password, unreachable, malformed answers, read-only, no secret leak."""

from __future__ import annotations

import logging
import time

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


async def test_shelly_gen2_digest_login(sh, caplog):
    caplog.set_level(logging.DEBUG)
    sh.password = "synthetic-shelly-digest-0003"
    with pytest.raises(AuthError, match="enter its password"):
        await poll(ShellyEmPlugin(), sh)
    with pytest.raises(AuthError, match="rejected") as e:
        await poll(ShellyEmPlugin(), sh, {"password": "synthetic-wrong-0004"})
    assert "synthetic-wrong-0004" not in str(e.value) and "Digest" not in str(e.value)
    p = ShellyEmPlugin()
    h = Harness(p, {"url": sh.url}, {"password": sh.password})
    try:
        snap = await p.poll(h.ctx)
        assert snap.facts["grid_w"] == 1250.5
        n = len(sh.requests)
        await p.poll(h.ctx)
        assert len(sh.requests) == n + 2  # the nonce is kept: no second 401
        sh.nonce = "synthetic-nonce-2"  # expired: one new challenge
        assert (await p.poll(h.ctx)).facts["grid_w"] == 1250.5
    finally:
        await h.sessions.close()
    assert len(set(sh.seen)) == len(sh.seen)  # no replayed header
    assert sh.password not in repr(snap) + caplog.text + " ".join(sh.seen) and sh.violations == []


async def test_shelly_gen2_refuses_a_weaker_digest(sh):
    sh.password, sh.algorithm = "synthetic-shelly-digest-0005", "MD5"
    with pytest.raises(AuthError, match="SHA-256"):
        await poll(ShellyEmPlugin(), sh, {"password": sh.password})
    assert sh.seen == []  # nothing derived from the password was sent


def _clock(plugin, at):
    plugin._day.now = lambda: at[0]


@pytest.mark.parametrize("cfg", [{}, {"model": "em1"}, {"generation": "1"}])
async def test_shelly_daily_energy(sh, cfg):
    at = [time.mktime((2026, 3, 10, 23, 59, 0, 0, 0, -1))]
    p = ShellyEmPlugin()
    _clock(p, at)
    h = Harness(p, {"url": sh.url, **cfg})
    try:
        f = (await p.poll(h.ctx)).facts
        assert "import_today_kwh" not in f  # started in the middle of a day
        at[0] += 120  # past midnight: the last reading of yesterday is the start
        sh.total += 2500
        sh.returned += 400
        snap = await p.poll(h.ctx)
        f = snap.facts
        check_golden("shelly_em_today", ShellyEmPlugin.widgets["today"](), view_of(snap))
        assert f["import_today_kwh"] == 2.5 and f["export_today_kwh"] == 0.4 and "pv_today_kwh" not in f
        sh.counters = False  # no counters: the power stays
        f = (await p.poll(h.ctx)).facts
        assert f["grid_w"] == 1250.5 and "import_today_kwh" not in f
    finally:
        await h.sessions.close()
    assert sh.violations == []


async def test_shelly_daily_energy_solar_and_changed_setup(sh):
    at = [time.mktime((2026, 3, 10, 23, 59, 0, 0, 0, -1))]
    p = ShellyEmPlugin()
    _clock(p, at)
    h = Harness(p, {"url": sh.url, "role": "pv", "invert": True})
    try:
        await p.poll(h.ctx)
        at[0] += 120
        sh.returned += 1500  # a turned clamp counts production as returned energy
        f = (await p.poll(h.ctx)).facts
        assert f["pv_today_kwh"] == 1.5 and "export_today_kwh" not in f
        h.ctx.config = {**h.ctx.config, "invert": False}  # other counters: the kept start values do not fit any more
        at[0] += 5
        assert "pv_today_kwh" not in (await p.poll(h.ctx)).facts
    finally:
        await h.sessions.close()
