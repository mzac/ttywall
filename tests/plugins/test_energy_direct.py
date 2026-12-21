"""Shared parts of the direct energy sources and the sparklines of the energy source."""

from __future__ import annotations

import pytest

from tests.plugins.harness import Harness, check_golden, view_of
import ttywall.plugins._energy_direct as E
from ttywall.plugins.energy import EnergyPlugin


async def poll(plugin, fake, secrets=None, **cfg):
    h = Harness(plugin, {"url": fake.url, **cfg}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_series_keeper_steps_and_caps():
    t = [0.0]
    k = E.SeriesKeeper(now=lambda: t[0], step=30.0)
    k.add("pv", 1)
    t[0] = 10
    k.add("pv", 2)  # inside the step: replaces the newest
    assert k.get("pv") == [2.0]
    for i in range(E.SPARK_POINTS + 20):
        t[0] += 30
        k.add("pv", i)
    assert len(k.get("pv")) == E.SPARK_POINTS


async def test_energy_source_publishes_ha_series():
    src = "ha1"
    f = {(src, "entity/sensor.example_pv/value"): 3.2, (src, "entity/sensor.example_pv/unit"): "kW",
         (src, "entity/sensor.example_pv/spark"): [1.0, 2.0, None, 3.2],
         (src, "entity/sensor.example_grid/value"): 100.0, (src, "entity/sensor.example_grid/unit"): "W",
         (src, "entity/sensor.example_grid/spark"): [10.0, 20.0]}
    h = Harness(EnergyPlugin(), {"source": src, "pv": "sensor.example_pv", "grid": "sensor.example_grid",
                                 "grid_invert": True}, facts=f)
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert snap.facts["pv_spark"] == [1000.0, 2000.0, 3200.0] and snap.facts["grid_spark"] == [-10.0, -20.0]
    assert "load_spark" not in snap.facts
