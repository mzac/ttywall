"""Test helpers shared by the S2 plugin tests: run a plugin type through the real Scheduler and Store."""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

from ttywall.config import PluginConfig
from ttywall.core.httpclient import HttpSessions
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.state import SourceState, Store
from ttywall.plugins.base import load_registry


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@asynccontextmanager
async def scheduled(clock: Callable[[], float], cfg: dict[str, Any], env: dict[str, str] | None = None
                    ) -> AsyncIterator[Store]:
    """Start one source of ``cfg`` (``{"id": ..., "type": ..., ...}``) in the Scheduler. Secrets in ``env`` are
    given as ``<name>_env`` references by the test. Back-off sleeps are parked, so a failure stays visible."""
    for k, v in (env or {}).items():
        os.environ[k] = v
    store = Store(clock=clock)
    park = asyncio.Event()

    async def sleep(_: float) -> None:
        await park.wait()

    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, sleep=sleep, clock=clock)
    sched.start([PluginConfig(cfg["id"], cfg["type"], cfg)])
    try:
        yield store
    finally:
        park.set()
        await sched.stop()
        await sessions.close()
        for k in env or {}:
            os.environ.pop(k, None)


async def wait_state(store: Store, sid: str, state: SourceState, timeout: float = 10.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while store.view(sid).status.state is not state:
        if asyncio.get_running_loop().time() > end:
            raise AssertionError(f"source {sid} is {store.view(sid).status.state}, wanted {state}")
        await asyncio.sleep(0.02)


async def wait_for(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out waiting for the condition")
        await asyncio.sleep(0.02)


class OffsetClock:
    """The real monotonic clock plus an offset that ``advance`` increases: time still flows, and a test can jump ahead."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset

    def advance(self, s: float) -> None:
        self.offset += s
