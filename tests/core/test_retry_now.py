"""``Scheduler.retry_now`` (#917): end the wait after a failure; nothing else."""

from __future__ import annotations

import asyncio

import pytest

from ttywall.config import PluginConfig
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import AUTH_RETRY, BACKOFF_START, SWEEP_EVERY, Scheduler
from ttywall.core.state import Store
from ttywall.plugin_api import AuthError, Plugin, Snapshot


async def _until(cond):
    for _ in range(200):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("timed out")


@pytest.mark.parametrize("error", [AuthError, ConnectionError])
async def test_retry_now_ends_the_wait_after_a_failure(error):
    runs = []
    waits = []

    class Flaky(Plugin):
        name = "flaky"

        async def run(self, ctx):
            runs.append(1)
            if len(runs) < 4:
                raise error("no")
            ctx.publish(Snapshot())
            await asyncio.Event().wait()

    class Registry:
        def get(self, _name):
            return Flaky

    async def sleep(seconds):  # the waits never end by themselves
        waits.append(seconds)
        await asyncio.Event().wait()

    sch = Scheduler(Store(), Registry(), RuleSet([]), sleep=sleep)
    sch.start([PluginConfig("s", "flaky", {"id": "s", "type": "flaky"})])

    def waiting(n):
        return len(runs) == n and sch._instances["s"].wake is not None

    try:
        assert sch.retry_now("nonesuch") is False
        for n in (1, 2, 3):
            await _until(lambda n=n: waiting(n))
            assert sch.retry_now("s") is True
            assert sch.retry_now("s") is False  # once per wait
        await _until(lambda: len(runs) == 4)
        assert sch.retry_now("s") is False  # running
        mine = [w for w in waits if w != SWEEP_EVERY]  # the stale sweeper sleeps too
        assert mine == ([AUTH_RETRY] * 3 if error is AuthError else [BACKOFF_START] * 3)  # a retry resets the back-off
    finally:
        await sch.stop()
