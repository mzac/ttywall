"""ceph plugin: cluster health, OSDs, placement groups and capacity from the Ceph manager's Prometheus module
(docs/plugins/ceph.md).

Read-only: a single ``GET`` of the module's ``/metrics`` page (port 9283 by default). It never logs in to the
dashboard, never calls the REST module and never runs a ``ceph`` command.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._promtext import Sample, clean, fetch, first, total
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, meter_row, notice, threshold_severity)

HEALTH = {0: Severity.OK, 1: Severity.WARN, 2: Severity.CRIT}
HEALTH_WORD = {0: "HEALTH_OK", 1: "HEALTH_WARN", 2: "HEALTH_ERR"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
# PG state counters of the module (ceph_pg_<state>): the ones that mean data is at risk or not served.
PG_BAD = ("degraded", "undersized", "inactive", "incomplete", "inconsistent", "stale", "down", "peering",
          "backfill_toofull", "recovery_toofull", "unknown")
PG_BUSY = ("backfilling", "recovering", "remapped", "scrubbing", "deep", "backfill_wait", "recovery_wait",
           "peered", "forced_backfill", "forced_recovery", "snaptrim")
PG_CRIT = {"inactive", "incomplete", "down", "stale", "unknown"}


class CephPlugin(Plugin):
    api = 1
    name = "ceph"
    title = "Ceph"
    category = "storage"
    summary = "Cluster health, OSDs, PGs and capacity from the Ceph manager's Prometheus module."
    keywords = ('storage', 'osd', 'pg', 'rados', 'rbd', 'cephfs', 'cluster')
    default_interval = 60.0
    secrets = {"token": "Bearer token, only when a proxy in front of the metrics page requires one (empty otherwise)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Metrics URL",
                    "description": "The manager's Prometheus module page, e.g. http://node1.example.net:9283/metrics",
                    "x-ttywall": {"order": 1}},
            "capacity_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 75,
                              "title": "Capacity warning (%)",
                              "description": "Raw cluster usage at or above this is a warning; 0 switches it off. "
                                             "Ceph's own nearfull/full checks show up as health checks as well",
                              "x-ttywall": {"order": 2}},
            "capacity_crit": {"type": "number", "minimum": 0, "maximum": 100, "default": 90,
                              "title": "Capacity critical (%)", "description": "As above, critical; 0 switches it off",
                              "x-ttywall": {"order": 3}},
            "ignore_checks": {"type": "array", "items": {"type": "string"}, "title": "Ignored health checks",
                              "description": "One per line: a health check code (e.g. OSD_SCRUB_ERRORS) that is "
                                             "never a problem here",
                              "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "osd_down: an OSD that is down; osd_out: up but out; pg: PGs that are "
                                        "degraded, undersized or inconsistent (inactive, incomplete, down and "
                                        "stale PGs are always critical)",
                         "properties": {"osd_down": {"enum": SEV_CHOICES, "default": "warn", "title": "osd_down"},
                                        "osd_out": {"enum": SEV_CHOICES, "default": "info", "title": "osd_out"},
                                        "pg": {"enum": SEV_CHOICES, "default": "warn", "title": "pg"}},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    async def poll(self, ctx: Context) -> Snapshot:
        data = await fetch(ctx, "Ceph")
        if "ceph_health_status" not in data:
            raise ValueError("no ceph_health_status in the answer; is this the manager's Prometheus module?")
        try:
            return self._build(data, ctx.config)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Ceph ({type(e).__name__})") from None

    def _build(self, data: Mapping[str, list[Sample]], config: Mapping[str, Any]) -> Snapshot:
        sev = {"osd_down": "warn", "osd_out": "info", "pg": "warn", **(config.get("severity") or {})}
        ignore = {str(c).strip().upper() for c in (config.get("ignore_checks") or [])} - {""}
        items: list[Item] = []

        status = int(first(data, "ceph_health_status") or 0)
        health_sev = HEALTH.get(status, Severity.CRIT)
        checks: list[dict[str, str]] = []
        for labels, v in data.get("ceph_health_detail", []):
            code = clean(labels.get("name", ""), 60)
            if v < 1 or not code or code.upper() in ignore:
                continue
            s = Severity.CRIT if labels.get("severity") == "HEALTH_ERR" else Severity.WARN
            checks.append({"name": code, "severity": s.name.lower()})
            items.append(Item(f"check/{code}", code.replace("_", " ").title()[:60], s, code,
                              labels={"kind": "check"}))
        listed = bool(data.get("ceph_health_detail"))
        # Older releases export no per-check page: the overall state still counts, with no detail.
        overall = health_sev
        if listed and not checks:
            overall = Severity.OK  # everything that is not OK is on the ignore list
        items.insert(0, Item("health", "Ceph cluster", overall, HEALTH_WORD.get(status, "HEALTH_?"),
                             labels={"kind": "cluster"}))

        up = {l.get("ceph_daemon", ""): v for l, v in data.get("ceph_osd_up", [])}
        inn = {l.get("ceph_daemon", ""): v for l, v in data.get("ceph_osd_in", [])}
        down = sorted(d for d, v in up.items() if v < 1)
        out = sorted(d for d, v in up.items() if v >= 1 and inn.get(d, 1) < 1)
        for d in down:
            items.append(Item(f"osd/{clean(d)}", clean(d), Severity.parse(sev["osd_down"]), "down",
                              labels={"kind": "osd"}))
        for d in out:
            items.append(Item(f"osd/{clean(d)}", clean(d), Severity.parse(sev["osd_out"]), "up, out",
                              labels={"kind": "osd"}))

        pgs: dict[str, int] = {}
        for st in PG_BAD + PG_BUSY + ("total", "active", "clean"):
            v = total(data, f"ceph_pg_{st}")
            if v is not None:
                pgs[st] = int(v)
        for st in PG_BAD:
            n = pgs.get(st, 0)
            if n > 0:
                s = Severity.CRIT if st in PG_CRIT else Severity.parse(sev["pg"])
                items.append(Item(f"pg/{st}", f"PGs {st}", s, f"{n} of {pgs.get('total', n)}", labels={"kind": "pg"}))

        total_b = first(data, "ceph_cluster_total_bytes")
        used_b = first(data, "ceph_cluster_total_used_bytes")
        pct = used_b / total_b * 100 if total_b and used_b is not None else None
        cap_warn = float(config.get("capacity_warn", 75)) or None
        cap_crit = float(config.get("capacity_crit", 90)) or None
        if pct is not None:
            cs = threshold_severity(pct, cap_warn, cap_crit)
            items.append(Item("capacity", "Ceph capacity", cs, f"{pct:.0f}% used", labels={"kind": "capacity"}))

        names = {l.get("pool_id", ""): clean(l.get("name", "")) for l, _ in data.get("ceph_pool_metadata", [])}
        pools = []
        for l, v in data.get("ceph_pool_percent_used", []):
            pools.append({"name": names.get(l.get("pool_id", ""), l.get("pool_id", "?")),
                          "used_pct": v * 100 if v <= 1 else v})
        pools.sort(key=lambda p: -p["used_pct"])

        facts = {"status": HEALTH_WORD.get(status, "HEALTH_?"), "health": health_sev.name.lower(),
                 "checks": checks[:50], "osd_total": len(up), "osd_up": len(up) - len(down),
                 "osd_in": sum(1 for d in up if inn.get(d, 1) >= 1), "osd_down": len(down), "osd_out": len(out),
                 "osds_down": down[:50], "osds_out": out[:50], "pgs": pgs, "capacity_bytes": total_b,
                 "used_bytes": used_b, "used_pct": pct, "capacity_warn": cap_warn, "capacity_crit": cap_crit,
                 "pools": pools[:30],
                 "problem_count": sum(1 for i in items if i.severity >= Severity.WARN)}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        data = await fetch(ctx, "Ceph")
        if "ceph_health_status" not in data:
            raise ValueError("no ceph_health_status in the answer; is this the manager's Prometheus module?")
        return f"connected; {HEALTH_WORD.get(int(first(data, 'ceph_health_status') or 0), 'HEALTH_?')}, " \
               f"{len(data.get('ceph_osd_up', []))} OSDs"


# ---- widgets ---------------------------------------------------------------------------------------------------

def _size(b: float | None) -> str:
    if not b:
        return "-"
    for unit, d in (("P", 1e15), ("T", 1e12), ("G", 1e9)):
        if b >= d:
            return f"{b / d:.3g}{unit}"
    return f"{b / 1e6:.0f}M"


class HealthWidget:
    """The overall state and one row per active health check, worst first. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("status"):
            notice(canvas, view, "no data")
            return
        s = f.get("health", "ok")
        fg = C_RED if s == "crit" else C_YELLOW if s == "warn" else C_GREEN
        canvas.text_ellipsis(0, 0, str(f["status"]), canvas.w, fg, bold=s != "ok")
        checks = sorted(f.get("checks") or [], key=lambda c: (c["severity"] != "crit", c["name"]))
        if self.max:
            checks = checks[: self.max]
        rows = [(Cell("ERR" if c["severity"] == "crit" else "WARN", C_RED if c["severity"] == "crit" else C_YELLOW, True),
                 Cell(c["name"], C_WHITE)) for c in checks]
        if rows and canvas.h > 1:
            draw_table(canvas.sub(0, 1, canvas.w, canvas.h - 1), (Column("", 4, 10), Column("CHECK", 8, 5)), rows)


class OsdsWidget:
    """OSDs up and in, placement group states and the OSDs that are down."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("osd_total") and not f.get("pgs"):
            notice(canvas, view, "no OSDs" if view.facts else "no data")
            return
        y = 0
        tot = f.get("osd_total", 0)
        for name, n, bad in (("up", f["osd_up"], f["osd_down"]), ("in", f["osd_in"], f["osd_out"])):
            if y < canvas.h:
                meter_row(canvas, y, f"OSD {name}", n / tot if tot else 0.0, f"{n}/{tot}",
                          C_YELLOW if bad else C_GREEN, 8, 7)
            y += 1
        pgs = f.get("pgs") or {}
        if pgs and y < canvas.h:
            n_clean, n_total = pgs.get("clean", 0), pgs.get("total", 0)
            bad = [(k, v) for k, v in pgs.items() if k in PG_BAD and v > 0]
            meter_row(canvas, y, "PG clean", n_clean / n_total if n_total else 0.0, f"{n_clean}/{n_total}",
                      C_RED if any(k in PG_CRIT for k, _ in bad) else C_YELLOW if bad else C_GREEN, 8, 9)
            y += 1
            line = " ".join(f"{k} {v}" for k, v in bad + [(k, pgs[k]) for k in PG_BUSY if pgs.get(k)])
            if line and y < canvas.h:
                canvas.text_ellipsis(0, y, line, canvas.w, C_YELLOW if bad else C_GREY)
                y += 1
        for label, key in (("down", "osds_down"), ("out", "osds_out")):
            if f.get(key) and y < canvas.h:
                canvas.text_ellipsis(0, y, f"{label}: " + " ".join(f[key]), canvas.w, C_YELLOW if label == "down" else C_GREY)
                y += 1


class CapacityWidget:
    """Raw cluster usage as a meter, then the fullest pools. Option ``max`` (pools)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        pct = f.get("used_pct")
        if pct is None:
            notice(canvas, view, "no capacity data" if view.facts else "no data")
            return
        warn, crit = f.get("capacity_warn"), f.get("capacity_crit")

        def colour(q: float, ok: int) -> int:
            return C_RED if crit and q >= crit else C_YELLOW if warn and q >= warn else ok

        fg = colour(pct, C_GREEN)
        meter_row(canvas, 0, "raw", pct / 100, f"{pct:.0f}% {_size(f['used_bytes'])}/{_size(f['capacity_bytes'])}", fg, 5, 16)
        pools = f.get("pools") or []
        if self.max:
            pools = pools[: self.max]
        for y, p in enumerate(pools[: max(0, canvas.h - 1)], 1):
            q = p["used_pct"]
            meter_row(canvas, y, p["name"], q / 100, f"{q:.0f}%", colour(q, C_DIM), 12, 4)


CephPlugin.widgets = {"health": HealthWidget, "capacity": CapacityWidget, "osds": OsdsWidget,
                      "problems": ProblemsWidget}

HealthWidget.size_hints = SizeHints((24, 3), (60, 12), None, "both")
OsdsWidget.size_hints = SizeHints((30, 4), (60, 8), None, "both")
CapacityWidget.size_hints = SizeHints((30, 2), (70, 10), None, "both")
