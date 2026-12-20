"""truenas plugin: TrueNAS alerts, pools, disk errors, replication and snapshot tasks (docs/plugins/truenas.md).
Read-only: a closed allow-list of ``GET`` requests under ``/api/v2.0``, with an API key. Alerts are never dismissed."""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView
from ttywall.plugin_api import TermProfile
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, Column, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, fmt_num, meter_row, notice, read_capped)

MAX_BODY = 8 * 1024 * 1024
MAX_LISTED = 200
# the closed allow-list of paths (relative to <url>/api/v2.0); every request is a GET
ALLOWED = ("/alert/list", "/pool", "/replication", "/pool/snapshottask")
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"alert_info": "info", "alert_warning": "warn", "alert_error": "crit", "alert_critical": "crit",
                     "pool_unhealthy": "crit", "pool_full": "warn", "pool_critical": "crit", "scrub_errors": "warn",
                     "disk_errors": "warn", "disk_faulted": "crit", "task_failed": "warn"}
LEVEL_KEY = {"INFO": "alert_info", "NOTICE": "alert_info", "WARNING": "alert_warning", "ERROR": "alert_error",
             "CRITICAL": "alert_critical", "ALERT": "alert_critical", "EMERGENCY": "alert_critical"}
# a spare that is waiting (AVAIL) or has taken over a disk (INUSE) is not a faulted disk
SPARE_OK = {"ONLINE", "AVAIL", "INUSE"}
LEVEL_ORDER = {"INFO": 0, "NOTICE": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4, "ALERT": 5, "EMERGENCY": 6}


def fmt_bytes(n: float) -> str:
    v = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(v) < 1024 or unit == "PiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} PiB"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _epoch(v: Any) -> float | None:
    """TrueNAS dates are ``{"$date": milliseconds}``."""
    if isinstance(v, Mapping):
        v = v.get("$date")
    n = _num(v)
    return n / 1000 if n is not None else None


def _text(v: Any, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


class TruenasPlugin(Plugin):
    api = 1
    name = "truenas"
    title = "TrueNAS"
    category = "servers"
    summary = "Alerts, pool health and usage, disk errors and replication/snapshot tasks from TrueNAS."
    keywords = ("nas", "zfs", "pool", "scrub", "alerts", "replication", "snapshot", "truenas scale", "truenas core")
    default_interval = 60.0
    secrets = {"api_key": "TrueNAS API key (Credentials, Local Users or API Keys), of a user with a read-only role"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "TrueNAS URL",
                    "description": "e.g. https://nas.example.com", "x-ttywall": {"order": 1}},
            "pools": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 50,
                      "title": "Pools", "description": "Only these; empty: every pool", "x-ttywall": {"order": 2}},
            "warn_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 85,
                           "title": "Pool warning at (%)", "x-ttywall": {"order": 3}},
            "crit_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 95,
                           "title": "Pool critical at (%)", "x-ttywall": {"order": 4}},
            "include_dismissed": {"type": "boolean", "default": True, "title": "Show dismissed alerts",
                                  "description": "Dismissed alerts stay on the list as acknowledged (and end when "
                                                 "TrueNAS drops them); off: they are not shown",
                                  "x-ttywall": {"order": 5}},
            "tasks": {"type": "boolean", "default": True, "title": "Replication and snapshot tasks",
                      "description": "A task whose last run failed is a problem", "x-ttywall": {"order": 6}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": t} for k, d, t in (
                             ("alert_info", "info", "alert level INFO or NOTICE"),
                             ("alert_warning", "warn", "alert level WARNING"),
                             ("alert_error", "crit", "alert level ERROR"),
                             ("alert_critical", "crit", "alert level CRITICAL, ALERT or EMERGENCY"),
                             ("pool_unhealthy", "crit", "pool not ONLINE or not healthy"),
                             ("pool_full", "warn", "pool above the warning level"),
                             ("pool_critical", "crit", "pool above the critical level"),
                             ("scrub_errors", "warn", "last scrub found errors"),
                             ("disk_errors", "warn", "a disk has read, write or checksum errors"),
                             ("disk_faulted", "crit", "a disk is not ONLINE"),
                             ("task_failed", "warn", "replication or snapshot task failed"))},
                         "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        w, c = options.get("warn_usage", 85), options.get("crit_usage", 95)
        if isinstance(w, (int, float)) and isinstance(c, (int, float)) and w > c:
            return ["warn_usage"], "the warning level must not be above the critical level"
        return None

    async def _get(self, ctx: Context, path: str, missing_ok: bool = False) -> list[Mapping[str, Any]] | None:
        """A GET of an allow-listed path: the list the API returns; ``None`` on 404/405/501 when ``missing_ok``."""
        if path not in ALLOWED:  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        key = ctx.secret("api_key", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/api/v2.0{path}", headers={
                "Authorization": f"Bearer {key}", "Accept": "application/json"}, allow_redirects=False) as r:
            if r.status in (401, 403):
                raise AuthError(f"TrueNAS rejected the API key (HTTP {r.status})")
            if missing_ok and r.status in (404, 405, 501):
                return None
            if r.status != 200:
                raise ConnectionError(f"TrueNAS answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the TrueNAS answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("TrueNAS answered non-JSON") from None
        if not isinstance(body, list):
            raise ValueError("unexpected answer from TrueNAS")
        return [x for x in body if isinstance(x, dict)]

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        warn, crit = float(cfg.get("warn_usage", 85)), float(cfg.get("crit_usage", 95))
        items: list[Item] = []

        alerts = await self._get(ctx, "/alert/list") or []
        listed_alerts: list[dict[str, Any]] = []
        for n, a in enumerate(alerts):
            level = str(a.get("level") or "").upper()
            if level not in LEVEL_KEY:  # a level this plugin does not know: shown as a warning, not dropped
                level = "WARNING"
            dismissed = bool(a.get("dismissed"))
            if dismissed and not cfg.get("include_dismissed", True):
                continue
            uid = _text(a.get("uuid") or a.get("id") or a.get("key"), 80) or f"{_text(a.get('klass'), 60)}-{n}"
            text = _text(a.get("formatted") or a.get("text") or a.get("klass"), 160)
            items.append(Item(f"alert/{uid}", _text(a.get("klass") or "alert", 60) or "alert",
                              Severity.parse(sev[LEVEL_KEY[level]]), text, since=_epoch(a.get("datetime")),
                              upstream_ack=dismissed, labels={"kind": "alert", "level": level.lower()}))
            listed_alerts.append({"level": level, "text": text[:100], "dismissed": dismissed})
        listed_alerts.sort(key=lambda a: (a["dismissed"], -LEVEL_ORDER[a["level"]]))
        live = [a for a in listed_alerts if not a["dismissed"]]
        worst = max((LEVEL_ORDER[a["level"]] for a in live), default=-1)

        wanted = {str(p) for p in cfg.get("pools") or []}
        pools: list[dict[str, Any]] = []
        for p in await self._get(ctx, "/pool") or []:
            name = _text(p.get("name"), 80)
            if not name or (wanted and name not in wanted):
                continue
            status = str(p.get("status") or "UNKNOWN").upper()
            size, alloc = _num(p.get("size")), _num(p.get("allocated"))
            pct = alloc / size * 100 if size and alloc is not None and size > 0 else 0.0
            level, why = Severity.OK, []
            healthy = status == "ONLINE" and p.get("healthy") is not False
            if not healthy:
                level, why = Severity.parse(sev["pool_unhealthy"]), [status if status != "ONLINE" else "not healthy"]
            elif pct >= crit:
                level, why = Severity.parse(sev["pool_critical"]), [f"{pct:.0f}% full"]
            elif pct >= warn:
                level, why = Severity.parse(sev["pool_full"]), [f"{pct:.0f}% full"]
            scan = p.get("scan") if isinstance(p.get("scan"), Mapping) else {}
            errors = _num(scan.get("errors")) or 0
            if str(scan.get("function") or "").upper() == "SCRUB" and errors > 0:
                why.append(f"scrub found {errors:.0f} errors")
                level = max(level, Severity.parse(sev["scrub_errors"]))
            items.append(Item(f"pool/{name}", name, level,
                              ", ".join(why) or f"{status}, {pct:.0f}% of {fmt_bytes(size or 0)}",
                              labels={"kind": "pool", "status": status.lower()}))
            bad_disks = 0
            for n, (group, d) in enumerate(_leaves(p.get("topology"))):
                dname = _text(d.get("disk") or d.get("device") or d.get("name") or d.get("guid"), 40) or f"#{n}"
                dstatus = str(d.get("status") or "ONLINE").upper()
                stats = d.get("stats") if isinstance(d.get("stats"), Mapping) else {}
                errs = sum(int(_num(stats.get(k)) or 0) for k in ("read_errors", "write_errors", "checksum_errors"))
                if dstatus not in (SPARE_OK if group == "spare" else ("ONLINE",)):
                    bad_disks += 1
                    items.append(Item(f"disk/{name}/{dname}", f"{name}: {dname}", Severity.parse(sev["disk_faulted"]),
                                      f"disk {dname} is {dstatus}", labels={"kind": "disk", "status": dstatus.lower()}))
                elif errs > 0:
                    bad_disks += 1
                    items.append(Item(f"disk/{name}/{dname}", f"{name}: {dname}", Severity.parse(sev["disk_errors"]),
                                      f"disk {dname}: {errs} read/write/checksum errors",
                                      labels={"kind": "disk", "status": "errors"}))
            pools.append({"name": name, "status": status, "healthy": healthy, "pct": round(pct, 1), "size": size or 0,
                          "allocated": alloc or 0, "bad_disks": bad_disks, "level": level.name.lower()})
        pools.sort(key=lambda p: (-p["pct"], p["name"]))

        failed_tasks = 0
        task_count = 0
        if cfg.get("tasks", True):
            for path, kind in (("/replication", "replication"), ("/pool/snapshottask", "snapshot")):
                for t in await self._get(ctx, path, missing_ok=True) or []:
                    st = t.get("state") if isinstance(t.get("state"), Mapping) else {}
                    state = str(st.get("state") or "").upper()
                    if t.get("enabled") is False or not state:
                        continue
                    task_count += 1
                    if state != "ERROR":
                        continue
                    failed_tasks += 1
                    label = _text(t.get("name") or (f"{t.get('dataset')}" if t.get("dataset") else t.get("id")), 80)
                    when = _epoch(st.get("datetime"))
                    ago = f" {fmt_age(max(0.0, now - when))} ago" if when else ""
                    items.append(Item(f"task/{kind}/{_text(t.get('id') or label, 40)}", f"{kind} {label}",
                                      Severity.parse(sev["task_failed"]),
                                      f"{kind} failed{ago}: {_text(st.get('error'), 80) or 'error'}",
                                      labels={"kind": "task", "task": kind}))

        facts: dict[str, Any] = {
            "alert_count": len(live), "alert_dismissed": len(listed_alerts) - len(live),
            "alert_worst": next((k.lower() for k, v in LEVEL_ORDER.items() if v == worst), ""),
            "alerts": listed_alerts[:MAX_LISTED], "pools": pools[:MAX_LISTED], "pool_count": len(pools),
            "pools_unhealthy": sum(1 for p in pools if not p["healthy"]),
            "fullest_pct": max((p["pct"] for p in pools), default=0.0),
            "disks_bad": sum(p["bad_disks"] for p in pools), "task_count": task_count, "tasks_failed": failed_tasks}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = len(await self._get(ctx, "/pool") or [])
        return f"connected; {n} pool{'s' if n != 1 else ''}"


def _leaves(topology: Any) -> list[tuple[str, Mapping[str, Any]]]:
    """(group, disk) for the disks of a pool topology (groups data, cache, log, spare, special, dedup; the children
    of a vdev are its disks)."""
    out: list[tuple[str, Mapping[str, Any]]] = []

    def walk(group: str, node: Any, depth: int) -> None:
        if not isinstance(node, Mapping) or depth > 4:
            return
        kids = node.get("children")
        if isinstance(kids, list) and kids:
            for k in kids:
                walk(group, k, depth + 1)
        elif node.get("type", "DISK") == "DISK":
            out.append((group, node))

    if isinstance(topology, Mapping):
        for group, vdevs in topology.items():
            for v in vdevs if isinstance(vdevs, list) else []:
                walk(str(group), v, 0)
    return out[:500]


# ---- widgets ------------------------------------------------------------------------------------------------

class SummaryWidget:
    """KPI blocks: alerts, fullest pool, tasks failed."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "pool_count" not in f:
            notice(canvas, view, "no data")
            return
        n, worst = f.get("alert_count", 0), f.get("alert_worst", "")
        bad = f.get("pools_unhealthy", 0)
        pools = f.get("pools") if isinstance(f.get("pools"), list) else []
        fullest = max(pools, key=lambda p: p.get("pct", 0), default={})
        full_fg = C_RED if bad or fullest.get("level") == "crit" else C_YELLOW if fullest.get("level") == "warn" \
            else C_WHITE
        pc = f["pool_count"]
        tiles = [Tile("alerts", fmt_num(n), C_GREEN if not n else C_RED if worst in ("error", "critical", "alert", "emergency")
                      else C_YELLOW, worst if n else "none"),
                 Tile("fullest pool", f"{f.get('fullest_pct', 0):.0f}%", full_fg,
                      f"{bad} unhealthy" if bad else f"{pc} pool{'s' if pc != 1 else ''}"),
                 Tile("failed tasks", fmt_num(f.get("tasks_failed", 0)), C_RED if f.get("tasks_failed") else C_GREEN,
                      f"of {f.get('task_count', 0)}")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class PoolsWidget:
    """One bar per pool: how full it is, red when it is not ONLINE."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        pools = view.facts.get("pools")
        if not isinstance(pools, list):
            notice(canvas, view, "no data")
            return
        if not pools:
            notice(canvas, view, "no pools")
            return
        name_w = min(20, max(len(p["name"]) for p in pools))
        texts = [p["status"] if p["status"] != "ONLINE" else "not healthy" if not p.get("healthy", True) else f"{p['pct']:3.0f}% of {fmt_bytes(p['size'])}" for p in pools]
        val_w = max(len(t) for t in texts)
        for y, (p, text) in enumerate(zip(pools[: canvas.h], texts)):
            fg = C_RED if not p.get("healthy", True) or p["level"] == "crit" else C_YELLOW if p["level"] == "warn" else C_GREEN
            meter_row(canvas, y, p["name"], p["pct"] / 100, text, fg, name_w, val_w)


class AlertsWidget:
    """The alert list, worst first, dismissed ones dim. Options ``max`` and ``only_active``."""
    COLUMNS = (Column("LEVEL", 5, 10), Column("ALERT", 10, 9), Column("", 1, 1))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_active = bool(o.get("only_active"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        alerts = view.facts.get("alerts")
        if not isinstance(alerts, list):
            notice(canvas, view, "no data")
            return
        if self.only_active:
            alerts = [a for a in alerts if not a["dismissed"]]
        if not alerts:
            notice(canvas, view, "no alerts")
            return
        if self.max:
            alerts = alerts[: self.max]
        rows = []
        for a in alerts:
            fg = C_GREY if a["dismissed"] else C_RED if LEVEL_ORDER[a["level"]] >= 3 else C_YELLOW \
                if LEVEL_ORDER[a["level"]] == 2 else C_WHITE
            rows.append((Cell(a["level"][:8], fg, not a["dismissed"]), Cell(a["text"], fg if a["dismissed"] else C_WHITE),
                         Cell("dismissed" if a["dismissed"] else "", C_GREY)))
        draw_table(canvas, self.COLUMNS, rows)


TruenasPlugin.widgets = {"summary": SummaryWidget, "pools": PoolsWidget, "alerts": AlertsWidget,
                         "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
PoolsWidget.size_hints = SizeHints((30, 3), (60, 8), None, "both")
AlertsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
