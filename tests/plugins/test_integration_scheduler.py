from __future__ import annotations

import asyncio

from ttywall.config import PluginConfig
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.state import SourceState, Store
from ttywall.plugins.base import load_registry


async def test_clock_and_selftest_via_scheduler(clock):
    store = Store(clock=clock)
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), clock=clock)
    sched.start(
        [
            PluginConfig("clk", "clock", {"id": "clk", "type": "clock", "interval": 0.01, "timezone": "UTC"}),
            PluginConfig("st", "selftest", {"id": "st", "type": "selftest", "interval": 0.01}),
        ]
    )
    await asyncio.sleep(0.1)
    await sched.stop()
    assert store.view("clk").facts["tz"] == "UTC"
    assert store.view("clk").status.state is SourceState.FRESH
    assert any(i.key == "demo/flap" for i in store.view("st").items)
    assert set(store.widget_factories("st")) == {"summary", "items", "graph"}
