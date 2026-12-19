"""selftest plugin: scripted fake problems to exercise the dashboard.

The state is a pure function of the elapsed time since the plugin started
(``scenario_at``), so it is deterministic and easy to test. Scenario keys:

- ``items``:   always-present items ``{key, title, severity?, detail?}``
- ``events``:  ``{at, until?, key, title?, severity, detail?}``, present from
               ``at`` (until ``until``, or forever)
- ``flaps``:   ``{key, title?, severity, period, detail?}``, bad for half of
               each period, ok for the other half
- ``stale``:   ``{at, for}`` publishes nothing, so the source goes stale
- ``fail``:    ``{at, for, auth?}`` raises (``auth: true`` raises AuthError)
- ``loop``:    restart the timeline every N seconds

With no scenario, a built-in demo runs (crit after 30 s, resolves after 120 s,
a flapping warn, loops every 3 min). Durations: seconds or ``"30s"``, ``"5m"``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ttywall.config import parse_duration
from ttywall.plugin_api import (AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot,
                                SourceView, TermProfile, big_number, fit_scale)
from ttywall.plugin_api import GraphWidget, Series, SizeHints

# private colour table (ANSI order); shared names live in render/widgets.py
_SEV_FG = {
    Severity.OK: 2,
    Severity.INFO: 6,
    Severity.WARN: 3,
    Severity.UNKNOWN: 8,
    Severity.CRIT: 1,
}
_GREY = 7
_WHITE = 15

DEMO_SCENARIO: dict[str, Any] = {
    "loop": "3m",
    "items": [
        {"key": "demo/ok", "title": "Demo service", "severity": "ok", "detail": "all good"},
        {"key": "demo/info", "title": "Demo notice", "severity": "info", "detail": "FYI"},
    ],
    "events": [
        {
            "at": "30s",
            "until": "2m",
            "key": "demo/disk",
            "title": "Demo disk",
            "severity": "crit",
            "detail": "volume 98% full",
        }
    ],
    "flaps": [{"key": "demo/flap", "title": "Demo flapper", "severity": "warn", "period": "20s", "detail": "latency high"}],
}

_DUR = {"oneOf": [{"type": "number", "minimum": 0}, {"type": "string"}]}
_SEV = {"enum": ["ok", "info", "warn", "crit", "unknown"]}


def _item_schema(required: Sequence[str], extra: Mapping[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {
        "key": {"type": "string", "minLength": 1},
        "title": {"type": "string"},
        "severity": _SEV,
        "detail": {"type": "string"},
    }
    props.update(extra)
    return {"type": "object", "required": list(required), "additionalProperties": False, "properties": props}


SCENARIO_PROPS: dict[str, Any] = {
    "loop": _DUR,
    "items": {"type": "array", "items": _item_schema(["key"], {})},
    "events": {
        "type": "array",
        "items": _item_schema(["at", "key", "severity"], {"at": _DUR, "until": _DUR}),
    },
    "flaps": {
        "type": "array",
        "items": _item_schema(["key", "severity", "period"], {"period": _DUR}),
    },
    "stale": {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["at", "for"],
            "additionalProperties": False,
            "properties": {"at": _DUR, "for": _DUR},
        },
    },
    "fail": {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["at", "for"],
            "additionalProperties": False,
            "properties": {"at": _DUR, "for": _DUR, "auth": {"type": "boolean"}},
        },
    },
}


class SelfTestFailure(RuntimeError):
    """Scripted failure."""


@dataclass(frozen=True)
class Outcome:
    snapshot: Snapshot | None  # None: publish nothing (stale window)
    fail: str | None = None  # "error" | "auth" | None


def _d(v: Any) -> float:
    return parse_duration(v)


def _mk(spec: Mapping[str, Any], sev: Severity) -> Item:
    return Item(
        key=str(spec["key"]),
        title=str(spec.get("title") or spec["key"]),
        severity=sev,
        detail=str(spec.get("detail", "")),
    )


def scenario_at(scn: Mapping[str, Any], t: float) -> Outcome:
    """What the plugin does ``t`` seconds after it started."""
    loop = _d(scn["loop"]) if scn.get("loop") else 0.0
    if loop > 0:
        t = t % loop
    for f in scn.get("fail", ()):
        at = _d(f["at"])
        if at <= t < at + _d(f["for"]):
            return Outcome(None, "auth" if f.get("auth") else "error")
    for s in scn.get("stale", ()):
        at = _d(s["at"])
        if at <= t < at + _d(s["for"]):
            return Outcome(None)
    items: dict[str, Item] = {}
    for spec in scn.get("items", ()):
        items[spec["key"]] = _mk(spec, Severity.parse(spec.get("severity", "ok")))
    for ev in scn.get("events", ()):
        at = _d(ev["at"])
        until = _d(ev["until"]) if "until" in ev else None
        if t >= at and (until is None or t < until):
            items[ev["key"]] = _mk(ev, Severity.parse(ev["severity"]))
    for fl in scn.get("flaps", ()):
        period = max(_d(fl["period"]), 0.001)
        bad = (t % period) < period / 2
        sev = Severity.parse(fl["severity"]) if bad else Severity.OK
        items[fl["key"]] = _mk(fl, sev)
    n_prob = sum(1 for i in items.values() if i.severity >= Severity.WARN)
    facts = {"uptime_s": int(t), "items": len(items), "problems": n_prob}
    return Outcome(Snapshot(items=tuple(items.values()), facts=facts))


# ---- widgets ---------------------------------------------------------------------


class SummaryWidget:
    """Counts per severity and the worst severity. Options: none."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        w = view.worst
        label = w.name if view.items else "NO DATA"
        canvas.text(0, 0, label, _SEV_FG.get(w, _GREY), bold=True)
        counts = {s: sum(1 for i in view.items if i.severity == s) for s in Severity}
        x = 0
        if canvas.h >= 2:
            for s in (Severity.CRIT, Severity.WARN, Severity.UNKNOWN, Severity.INFO, Severity.OK):
                x += canvas.text(x, 1, f"{s.name.lower()} {counts[s]}  ", _SEV_FG[s], max_w=canvas.w - x)
        if canvas.h >= 3:
            age = view.age
            state = view.status.state.value
            canvas.text(0, 2, f"{state}" + ("" if age is None else f" {int(age)}s ago"), _GREY)
        if canvas.h >= 4 and view.items:
            # spare rows: the problem count as big digits below the text lines
            n = str(len(view.problems))
            k = fit_scale(n, canvas.w, canvas.h - 4, caps.glyphs, 6)
            if k:
                big_number(canvas, 0, 4, n, _SEV_FG.get(w, _GREY), k)


class ItemsWidget:
    """One row per item, worst first. Options: ``all`` (bool, default false: problems only), ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.show_all = bool(o.get("all", False))
        self.max = int(o["max"]) if "max" in o else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in view.items if self.show_all or i.severity >= Severity.WARN]
        items.sort(key=lambda i: (-int(i.severity), i.title))
        if self.max is not None:
            items = items[: self.max]
        if not items:
            canvas.text(0, 0, "no problems" if view.items else "no data", _GREY)
            return
        bullet = caps.glyphs.bullet
        for row, it in enumerate(items[: canvas.h]):
            fg = _SEV_FG.get(it.severity, _GREY)
            x = canvas.text(0, row, f"{bullet} ", fg, bold=True)
            x += canvas.text_ellipsis(x, row, it.title, max(0, canvas.w - x), _WHITE)
            if it.detail and canvas.w - x > 6:
                canvas.text_ellipsis(x + 2, row, it.detail, canvas.w - x - 2, _GREY)


# ---- plugin ----------------------------------------------------------------------


class SelfTestPlugin(Plugin):
    api = 1
    name = "selftest"
    category = "builtin"
    summary = "Synthetic items to try ttywall out."
    keywords = ('demo', 'test', 'fake')
    default_interval = 5.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {**SCENARIO_PROPS,
                       "wan_series": {"type": "boolean", "default": False, "title": "Synthetic WAN series",
                                      "description": "Also publish 24 h of made-up WAN traffic and latency as series "
                                                     "(wan.rx ...) and a WAN address fact (wan/ip, 203.0.113.7), for the graph widget (demo and screenshots)"}},
    }
    widgets = {"summary": SummaryWidget, "items": ItemsWidget, "graph": GraphWidget}

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._t0: float | None = None

    def scenario(self, config: Mapping[str, Any]) -> Mapping[str, Any]:
        if any(k in config for k in SCENARIO_PROPS):
            return config
        return DEMO_SCENARIO

    def outcome(self, config: Mapping[str, Any]) -> Outcome:
        now = self._now()
        if self._t0 is None:
            self._t0 = now
        return scenario_at(self.scenario(config), now - self._t0)

    async def poll(self, ctx: Context) -> Snapshot:
        out = self.outcome(ctx.config)
        if out.fail == "auth":
            raise AuthError("selftest: scripted authentication failure")
        if out.fail:
            raise SelfTestFailure("selftest: scripted failure")
        if out.snapshot is None:
            # stale window: wait without publishing. collect() sleeps afterwards.
            raise _Skip
        if ctx.config.get("wan_series"):
            from dataclasses import replace

            facts = {**out.snapshot.facts, "wan/ip": "203.0.113.7"}  # a documentation address, like the unifi fact
            return replace(out.snapshot, facts=facts, series=synthetic_wan_series(time.time()))
        return out.snapshot

    async def collect(self, ctx: Context):  # type: ignore[override]
        import asyncio

        while True:
            try:
                yield await self.poll(ctx)
            except _Skip:
                pass
            await asyncio.sleep(ctx.interval)


def synthetic_wan_series(now: float) -> tuple[Series, ...]:
    """24 h of made-up 5-minute WAN points ending at ``now``: an evening swell, short bursts, a latency bump."""
    import math
    import random

    pts: dict[str, list[tuple[float, float]]] = {k: [] for k in ("rx", "rx_max", "tx", "tx_max", "latency", "latency_max", "loss")}
    end = int(now // 300) * 300
    for i in range(289):
        t = end - (288 - i) * 300
        r = random.Random(t)
        x = i / 288
        evening = max(0.0, math.sin((x - 0.15) * math.pi * 1.5)) ** 2
        rx = 2e6 + evening * 18e6 * r.random() + (r.random() < 0.05) * r.uniform(40e6, 220e6)
        tx = 0.4e6 + r.random() * 1.5e6 + (r.random() < 0.03) * r.uniform(5e6, 14e6)
        lat = 11 + r.random() * 4 + (28 if 205 <= i <= 212 else 0)
        for k, v in (("rx", rx), ("rx_max", rx * r.uniform(1.4, 2.6)), ("tx", tx), ("tx_max", tx * r.uniform(1.3, 2.2)),
                     ("latency", lat), ("latency_max", lat * r.uniform(1.2, 2.0)), ("loss", 2.0 if r.random() < 0.04 else 0.0)):
            pts[k].append((t, v))
    units = {"rx": "bit/s", "rx_max": "bit/s", "tx": "bit/s", "tx_max": "bit/s", "latency": "ms", "latency_max": "ms", "loss": "%"}
    return tuple(Series(f"wan.{k}", units[k], tuple(v)) for k, v in pts.items())


class _Skip(Exception):
    pass


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
ItemsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
