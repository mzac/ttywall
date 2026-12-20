"""Shared helpers for plugin tests: a Context wired to the real shared HTTP sessions, golden frames."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

import pytest

from ttywall.core.httpclient import HttpSessions
from ttywall.core.state import Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import Canvas, Context, Plugin
from ttywall.render.cells import Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

GOLDEN = Path(__file__).resolve().parent / "golden"
T0 = 1_800_000_000.0


class Harness:
    """Runs ``plugin.run(ctx)`` in a task; collects what it publishes and its status calls."""

    def __init__(self, plugin: Plugin, config: Mapping[str, Any], secrets: Mapping[str, str] | None = None,
                 interval: float = 1.0, facts: Mapping[tuple[str, str], Any] | None = None,
                 health: Mapping[str, Any] | None = None) -> None:
        self.plugin = plugin
        self.snaps: list[Snapshot] = []
        self.statuses: list[tuple[SourceState, str | None]] = []
        self.sessions = HttpSessions()
        sec = dict(secrets or {})
        self.ctx = Context("t1", {"id": "t1", "type": plugin.name, **config}, publish=self.snaps.append,
                           set_status=lambda s, e=None: self.statuses.append((s, e)), interval=interval,
                           http_factory=self.sessions, secret_lookup=lambda cfg, name: sec.get(name),
                           fact_lookup=(lambda s, k: dict(facts).get((s, k))) if facts is not None else None,
                           source_lookup=(lambda s: dict(health).get(s)) if health is not None else None)
        self.task: asyncio.Task | None = None

    @property
    def last(self) -> Snapshot:
        return self.snaps[-1]

    def start(self) -> asyncio.Task:
        self.task = asyncio.create_task(self.plugin.run(self.ctx))
        return self.task

    async def until(self, pred: Callable[[], bool], timeout: float = 5.0) -> None:
        end = asyncio.get_running_loop().time() + timeout
        while not pred():
            if self.task is not None and self.task.done():
                self.task.result()  # raises the plugin's error
                raise AssertionError("plugin returned before the condition held")
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("timed out waiting for the condition")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.sessions.close()

    def item(self, key: str):
        return next((i for i in self.last.items if i.key == key), None)


def view_of(snap: Snapshot, now: float = T0, age: float = 0.0, state: SourceState = SourceState.FRESH) -> SourceView:
    return SourceView("t1", snap.items, snap.facts, SourceStatus(state=state, last_ok=now - age), now)


# linux-blocks = the console font the client patched (the usual case); linux = a stock font, at one size
SIZES = (("40x8", 40, 8, (LINUX_BLOCKS, LINUX, XTERM)), ("80x24", 80, 24, (LINUX_BLOCKS, LINUX, XTERM)),
         ("240x67", 240, 67, (LINUX_BLOCKS,)))


def render(widget: Any, view: SourceView, w: int, h: int, profile: Any) -> str:
    g = Grid(w, h)
    widget.render(view, Canvas(g, 0, 0, w, h, profile.glyphs), profile)
    out = g.text_lines()
    out.append("--- fg")
    out += ["".join(f"{g.fg[y * g.cols + x]:x}" for x in range(g.cols)) for y in range(g.rows)]
    return "\n".join(l.rstrip() if not l.startswith(("---",)) else l for l in out) + "\n"


# every profile at every size (the adsb radar: its drawing differs per glyph set and per size)
ALL_SIZES = tuple((label, w, h, (LINUX, LINUX_BLOCKS, XTERM)) for label, w, h, _ in SIZES)


def check_golden(name: str, widget: Any, view: SourceView, sizes: Any = SIZES) -> None:
    """Golden frames of ``widget`` at 40x8 and 80x24 (linux and xterm) and 240x67 (linux).
    Regenerate with ``UPDATE_GOLDEN=1`` only after reviewing the change."""
    parts = []
    for label, w, h, profiles in sizes:
        for prof in profiles:
            parts.append(f"=== {label} {prof.name} ===\n{render(widget, view, w, h, prof)}")
    got = "".join(parts)
    path = GOLDEN / f"{name}.txt"
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        GOLDEN.mkdir(exist_ok=True)
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail(f"golden {name} did not exist; created, review it and re-run")
        return
    assert got == path.read_text(encoding="utf-8"), f"golden {name} differs (UPDATE_GOLDEN=1 to regenerate)"
