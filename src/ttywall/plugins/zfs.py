"""zfs plugin: ZFS pool health and capacity from an exporter's Prometheus page (docs/plugins/zfs.md).

Read-only: one ``GET`` of ``/metrics`` from ``zfs_exporter`` (``zfs_pool_*``) or ``node_exporter`` with its zfs
collector (``node_zfs_zpool_state``). ttywall never runs ``zpool`` or ``zfs``.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._promtext import Sample, clean, fetch, first, total
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, notice, threshold_severity)

# zfs_exporter: zfs_pool_health 0..6 (the order of zpool's states)
STATES = ("ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL", "REMOVED", "SUSPENDED")
SEV_CHOICES = ["ok", "info", "warn", "crit"]
STATE_SEV = {"ONLINE": "ok", "DEGRADED": "crit", "FAULTED": "crit", "OFFLINE": "crit", "UNAVAIL": "crit",
             "REMOVED": "crit", "SUSPENDED": "crit"}


class ZfsPlugin(Plugin):
    api = 1
    name = "zfs"
    title = "ZFS"
    category = "storage"
    summary = "ZFS pool health and capacity from zfs_exporter or node_exporter."
    keywords = ('zpool', 'storage', 'pool', 'truenas', 'openzfs', 'degraded', 'scrub')
    default_interval = 120.0
    secrets = {"token": "Bearer token, only when a proxy in front of the exporter requires one (empty otherwise)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Metrics URL",
                    "description": "The exporter's metrics page, e.g. http://node1.example.net:9134/metrics "
                                   "(zfs_exporter) or http://node1.example.net:9100/metrics (node_exporter)",
                    "x-ttywall": {"order": 1}},
            "capacity_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 80,
                              "title": "Capacity warning (%)",
                              "description": "A pool at or above this is a warning; 0 switches it off "
                                             "(needs zfs_exporter: node_exporter has no pool sizes)",
                              "x-ttywall": {"order": 2}},
            "capacity_crit": {"type": "number", "minimum": 0, "maximum": 100, "default": 90,
                              "title": "Capacity critical (%)", "description": "As above, critical; 0 switches it off",
                              "x-ttywall": {"order": 3}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored pools",
                       "description": "One per line: a pool name that is never a problem",
                       "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "degraded: pool DEGRADED; faulted: FAULTED, UNAVAIL, SUSPENDED, REMOVED; "
                                        "offline: OFFLINE",
                         "properties": {"degraded": {"enum": SEV_CHOICES, "default": "crit", "title": "degraded"},
                                        "faulted": {"enum": SEV_CHOICES, "default": "crit", "title": "faulted"},
                                        "offline": {"enum": SEV_CHOICES, "default": "crit", "title": "offline"}},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    async def poll(self, ctx: Context) -> Snapshot:
        data = await fetch(ctx, "The ZFS exporter")
        self._check(data)
        try:
            return self._build(data, ctx.config)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from the ZFS exporter ({type(e).__name__})") from None

    @staticmethod
    def _check(data: Mapping[str, list[Sample]]) -> None:
        if "zfs_pool_health" not in data and "node_zfs_zpool_state" not in data:
            raise ValueError("no zfs_pool_health or node_zfs_zpool_state in the answer; is the ZFS collector on?")

    @staticmethod
    def _states(data: Mapping[str, list[Sample]]) -> dict[str, str]:
        """pool -> state, from either exporter."""
        out: dict[str, str] = {}
        for labels, v in data.get("zfs_pool_health", []):
            pool = clean(labels.get("pool", ""), 60)
            if pool:
                out[pool] = STATES[int(v)] if 0 <= int(v) < len(STATES) else "UNKNOWN"
        for labels, v in data.get("node_zfs_zpool_state", []):
            pool = clean(labels.get("zpool", ""), 60)
            if pool and v >= 1 and pool not in out:
                out[pool] = clean(labels.get("state", "unknown"), 12).upper()
        return out

    def _build(self, data: Mapping[str, list[Sample]], config: Mapping[str, Any]) -> Snapshot:
        sev = {"degraded": "crit", "faulted": "crit", "offline": "crit", **(config.get("severity") or {})}
        ignore = {str(p).strip() for p in (config.get("ignore") or [])} - {""}
        warn = float(config.get("capacity_warn", 80)) or None
        crit = float(config.get("capacity_crit", 90)) or None

        def per_pool(name: str) -> dict[str, float]:
            return {clean(l.get("pool", ""), 60): v for l, v in data.get(name, [])}

        size, alloc = per_pool("zfs_pool_size_bytes"), per_pool("zfs_pool_allocated_bytes")
        frag = per_pool("zfs_pool_fragmentation_ratio")
        ro = per_pool("zfs_pool_readonly")
        items: list[Item] = []
        pools: list[dict[str, Any]] = []
        for pool, state in sorted(self._states(data).items()):
            if pool in ignore:
                continue
            key = "degraded" if state == "DEGRADED" else "offline" if state == "OFFLINE" else "faulted"
            s = Severity.OK if state == "ONLINE" else Severity.parse(sev[key])
            reasons = [] if state == "ONLINE" else [state]
            cs = Severity.OK
            pct = alloc[pool] / size[pool] * 100 if size.get(pool) and pool in alloc else None
            if pct is not None:
                cs = threshold_severity(pct, warn, crit)
                if cs > s:
                    s = cs
                if cs != Severity.OK:
                    reasons.append(f"{pct:.0f}% full")
            if ro.get(pool):
                reasons.append("read-only")
                s = max(s, Severity.WARN)
            items.append(Item(f"pool/{pool}", f"Pool {pool}", s, ", ".join(reasons) or
                              (f"ONLINE, {pct:.0f}% used" if pct is not None else "ONLINE"), labels={"kind": "pool"}))
            pools.append({"name": pool, "state": state, "used_pct": pct, "size": size.get(pool),
                          "allocated": alloc.get(pool), "frag": frag.get(pool) if pool in frag else None,
                          "readonly": bool(ro.get(pool)), "severity": s.name.lower(),
                          "cap_severity": cs.name.lower()})
        facts = {"pools": pools, "pool_count": len(pools),
                 "unhealthy": sum(1 for p in pools if p["state"] != "ONLINE"),
                 "problem_count": sum(1 for i in items if i.severity >= Severity.WARN),
                 "used_pct_max": max((p["used_pct"] for p in pools if p["used_pct"] is not None), default=None)}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        data = await fetch(ctx, "The ZFS exporter")
        self._check(data)
        n = len(self._states(data))
        return f"connected; {n} pool{'s' if n != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------

_RANK = {"crit": 0, "warn": 1, "info": 2, "ok": 3}


def _size(b: float | None) -> str:
    if not b:
        return "-"
    for unit, d in (("P", 1e15), ("T", 1e12), ("G", 1e9)):
        if b >= d:
            return f"{b / d:.3g}{unit}"
    return f"{b / 1e6:.0f}M"


class PoolsWidget:
    """One row per pool, worst first: state, name, used %, size, fragmentation. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        pools = view.facts.get("pools")
        if not pools:
            notice(canvas, view, "no pools" if view.items or view.facts else "no data")
            return
        pools = sorted(pools, key=lambda p: (_RANK.get(p["severity"], 3), p["name"]))
        if self.max:
            pools = pools[: self.max]
        rows = []
        for p in pools:
            s = p["severity"]
            fg = C_RED if s == "crit" else C_YELLOW if s == "warn" else C_GREEN
            u = p["used_pct"]
            cap = p.get("cap_severity", "ok")
            rows.append((Cell(p["state"][:8], fg, s != "ok"), Cell(p["name"], C_WHITE),
                         Cell(f"{u:.0f}%" if u is not None else "-",
                              C_RED if cap == "crit" else C_YELLOW if cap == "warn" else C_DIM),
                         Cell(_size(p["size"]), C_DIM),
                         Cell(f"{p['frag'] * 100 if p['frag'] is not None and p['frag'] <= 1 else p['frag']:.0f}%"
                              if p["frag"] is not None else "-", C_DIM)))
        draw_table(canvas, (Column("", 8, 10), Column("POOL", 6, 9, max_width=28), Column("USED", 4, 8, "r"),
                            Column("SIZE", 4, 4, "r"), Column("FRAG", 4, 3, "r")), rows)


ZfsPlugin.widgets = {"pools": PoolsWidget, "problems": ProblemsWidget}

PoolsWidget.size_hints = SizeHints((32, 4), (70, 12), None, "both")
