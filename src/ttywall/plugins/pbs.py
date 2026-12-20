"""pbs plugin: Proxmox Backup Server (docs/plugins/pbs.md). Read-only: a closed allow-list of ``GET`` requests under
``/api2/json``, with an API token that has the Audit role only."""

from __future__ import annotations

import fnmatch
import json
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, fmt_num, meter_row, notice, read_capped)

MAX_BODY = 8 * 1024 * 1024
MAX_GROUPS = 500
MAX_LISTED = 300
NAME = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}"
# the closed allow-list: every request is a GET to one of these paths (relative to <url>/api2/json)
ALLOWED = (
    re.compile(r"^/status/datastore-usage$"),
    re.compile(rf"^/admin/datastore/{NAME}/groups$"),
    re.compile(rf"^/admin/datastore/{NAME}/namespace$"),
    re.compile(r"^/nodes/localhost/tasks$"),
)
NAMESPACE = re.compile(rf"^{NAME}(/{NAME}){{0,7}}$")
MAX_NAMESPACES = 100
TOKEN_ID = re.compile(r"^[^\s@!:]{1,64}@[A-Za-z0-9._-]{1,32}![A-Za-z0-9._-]{1,64}$")
# worker types that are jobs of the server itself; "verification" ones are the verify type
VERIFY_TYPES = {"verificationjob", "verify", "verify_group", "verify_snapshot"}
JOB_TYPES = VERIFY_TYPES | {"garbage_collection", "prunejob", "prune", "syncjob", "backup"}
TYPE_WORD = {"garbage_collection": "garbage collection", "verificationjob": "verify", "verify": "verify",
             "verify_group": "verify", "verify_snapshot": "verify", "prunejob": "prune", "prune": "prune",
             "syncjob": "sync", "backup": "backup"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"datastore_unavailable": "crit", "datastore_full": "warn", "datastore_critical": "crit", "backup_late": "warn",
                     "backup_very_late": "crit", "verify_failed": "crit", "task_failed": "warn"}


_RANK = {"crit": 0, "warn": 1, "info": 2, "unknown": 3, "ok": 4}
_FG = {"crit": C_RED, "warn": C_YELLOW, "ok": C_GREEN, "info": C_GREY, "unknown": C_GREY}


def fmt_bytes(n: float) -> str:
    v = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(v) < 1024 or unit == "TiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TiB"


class PbsPlugin(Plugin):
    api = 1
    name = "pbs"
    title = "Proxmox Backup Server"
    category = "servers"
    summary = "Datastore usage, backup age per group and failed jobs from Proxmox Backup Server."
    keywords = ("backup", "proxmox", "datastore", "verify", "garbage collection", "prune")
    default_interval = 600.0
    secrets = {"token_secret": "Secret of the API token (token with the Audit role on /)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url", "token_id"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Server URL",
                    "description": "e.g. https://pbs.example.com:8007", "x-ttywall": {"order": 1}},
            "token_id": {"type": "string", "pattern": r"^[^\s@!:]{1,64}@[A-Za-z0-9._-]{1,32}![A-Za-z0-9._-]{1,64}$",
                         "title": "API token ID", "description": "user@realm!tokenname, e.g. wall@pbs!ttywall",
                         "x-ttywall": {"order": 2}},
            "datastores": {"type": "array", "items": {"type": "string", "pattern": f"^{NAME}$"}, "maxItems": 50,
                           "title": "Datastores", "description": "Only these; empty: every datastore the token can see",
                           "x-ttywall": {"order": 3}},
            "ignore_groups": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 100,
                              "title": "Ignore backup groups",
                              "description": "Patterns of store/type/id or store/namespace/type/id (for example "
                                             "main/vm/9*, */host/test-* or main/lab/*): "
                                             "not shown and never late", "x-ttywall": {"order": 4}},
            "warn_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 85,
                           "title": "Datastore warning at (%)", "x-ttywall": {"order": 5}},
            "crit_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 95,
                           "title": "Datastore critical at (%)", "x-ttywall": {"order": 6}},
            "backup_warn_hours": {"type": "number", "minimum": 0, "maximum": 8760, "default": 26,
                                  "title": "Backup late after (hours)",
                                  "description": "Age of a group's newest backup; 0: off", "x-ttywall": {"order": 7}},
            "backup_crit_hours": {"type": "number", "minimum": 0, "maximum": 8760, "default": 50,
                                  "title": "Backup very late after (hours)", "description": "0: off",
                                  "x-ttywall": {"order": 8}},
            "task_window_hours": {"type": "number", "minimum": 1, "maximum": 720, "default": 72,
                                  "title": "Look at tasks of the last (hours)",
                                  "description": "A failed garbage collection, verify, prune, sync or backup task is a "
                                                 "problem until the same job runs well again, or this time passes",
                                  "x-ttywall": {"order": 9, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": t} for k, d, t in (
                             ("datastore_unavailable", "crit", "datastore unavailable (offline, not mounted, "
                                                               "maintenance)"),
                             ("datastore_full", "warn", "datastore above the warning level"),
                             ("datastore_critical", "crit", "datastore above the critical level"),
                             ("backup_late", "warn", "backup late"),
                             ("backup_very_late", "crit", "backup very late"),
                             ("verify_failed", "crit", "verify task failed"),
                             ("task_failed", "warn", "garbage collection, prune, sync or backup task failed"))},
                         "x-ttywall": {"order": 10, "advanced": True}},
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

    # ---- requests -----------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   missing_ok: bool = False) -> Any:
        """The ``data`` list of a GET; ``None`` for HTTP 400/404/501 when ``missing_ok`` (an older server)."""
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token_id = str(ctx.config.get("token_id") or "")
        if not TOKEN_ID.match(token_id):
            raise ValueError("token_id must look like user@realm!tokenname")
        secret = ctx.secret("token_secret", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Authorization": f"PBSAPIToken={token_id}:{secret}", "Accept": "application/json"}
        async with ctx.http().get(f"{base}/api2/json{path}", params=params, headers=headers,
                                  allow_redirects=False) as r:
            if r.status in (401, 403):
                raise AuthError(f"Proxmox Backup Server rejected the API token (HTTP {r.status})")
            if missing_ok and r.status in (400, 404, 501):
                return None
            if r.status != 200:
                raise ConnectionError(f"Proxmox Backup Server answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Proxmox Backup Server answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Proxmox Backup Server answered non-JSON") from None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise ValueError("unexpected answer from Proxmox Backup Server")
        return [x for x in data if isinstance(x, dict)]

    # ---- poll ---------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        wanted = {str(d) for d in cfg.get("datastores") or []}
        ignore = [str(p) for p in cfg.get("ignore_groups") or []]
        warn_use, crit_use = float(cfg.get("warn_usage", 85)), float(cfg.get("crit_usage", 95))
        warn_h, crit_h = float(cfg.get("backup_warn_hours", 26)), float(cfg.get("backup_crit_hours", 50))
        items: list[Item] = []
        facts: dict[str, Any] = {}

        stores: list[dict[str, Any]] = []
        for d in await self._get(ctx, "/status/datastore-usage"):
            name = str(d.get("store") or "")
            if not re.fullmatch(NAME, name) or (wanted and name not in wanted):
                continue
            total, used, err = d.get("total"), d.get("used"), d.get("error")
            if err or (total is None and used is None):  # offline, removable and not mounted, maintenance
                why = " ".join(str(err or "no usage reported").split())[:120]
                items.append(Item(f"datastore/{name}", name, Severity.parse(sev["datastore_unavailable"]),
                                  f"unavailable: {why}", labels={"kind": "datastore", "datastore": name}))
                stores.append({"name": name, "used": 0, "total": 0, "pct": 0.0, "level": "unavailable",
                               "error": why})
                continue
            if not isinstance(total, (int, float)) or not isinstance(used, (int, float)) or isinstance(total, bool):
                raise ValueError("unexpected datastore entry from Proxmox Backup Server")
            pct = 100.0 * used / total if total > 0 else 0.0
            level = (Severity.parse(sev["datastore_critical"]) if pct >= crit_use
                     else Severity.parse(sev["datastore_full"]) if pct >= warn_use else Severity.OK)
            est = d.get("estimated-full-date")
            full = time.strftime("%Y-%m-%d", time.gmtime(float(est))) if isinstance(est, (int, float)) and est > 0 else ""
            detail = f"{pct:.0f}% used, {fmt_bytes(total - used)} free" + (f", full about {full}" if full else "")
            items.append(Item(f"datastore/{name}", name, level, detail,
                              labels={"kind": "datastore", "datastore": name}))
            stores.append({"name": name, "used": int(used), "total": int(total), "pct": round(pct, 1),
                           "level": level.name.lower()})
        stores.sort(key=lambda s: (s["level"] != "unavailable", -s["pct"]))
        facts["datastores"] = stores[:MAX_LISTED]
        facts["datastore_count"] = len(stores)
        facts["fullest_pct"] = max((s["pct"] for s in stores), default=0.0)
        facts["datastores_unavailable"] = sum(1 for s in stores if s["level"] == "unavailable")

        backups: list[dict[str, Any]] = []
        for st in sorted(s["name"] for s in stores if s["level"] != "unavailable"):
            groups = []
            for ns in await self._namespaces(ctx, st):
                for g in await self._get(ctx, f"/admin/datastore/{quote(st, safe='')}/groups",
                                         {"ns": ns} if ns else None):
                    groups.append((ns, g))
            for ns, g in groups:
                typ, gid, last = str(g.get("backup-type") or ""), str(g.get("backup-id") or ""), g.get("last-backup")
                if not typ or not gid:
                    continue
                path = f"{st}/{ns}/{typ}/{gid}" if ns else f"{st}/{typ}/{gid}"
                if any(fnmatch.fnmatchcase(path, p) for p in ignore) or len(backups) >= MAX_GROUPS:
                    continue
                ok = isinstance(last, (int, float)) and not isinstance(last, bool) and last > 0
                age = max(0.0, now - float(last)) if ok else None
                level = Severity.OK
                if age is None or (crit_h and age >= crit_h * 3600):
                    level = Severity.parse(sev["backup_very_late"])
                elif warn_h and age >= warn_h * 3600:
                    level = Severity.parse(sev["backup_late"])
                if age is None:
                    detail = "no backup yet"
                else:
                    detail = f"last backup {fmt_age(age)} ago" + (", late" if level is not Severity.OK else "")
                items.append(Item(f"backup/{path}", path, level, detail, labels={
                    "kind": "backup", "backup": path, "backup_last_ok": f"{float(last):.0f}" if ok else ""}))
                backups.append({"name": path, "age": age, "level": level.name.lower()})
        backups.sort(key=lambda b: (_RANK.get(b["level"], 9), -(b["age"] if b["age"] is not None else 1e12)))
        facts["backups"] = backups[:MAX_LISTED]
        facts["backup_count"] = len(backups)
        facts["backups_late"] = sum(1 for b in backups if b["level"] != "ok")

        window = float(cfg.get("task_window_hours", 72)) * 3600
        tasks = await self._get(ctx, "/nodes/localhost/tasks",
                                {"since": str(int(now - window)), "limit": "500"})
        newest: dict[tuple[str, str], dict[str, Any]] = {}
        for t in tasks:
            typ, wid, start, status = (str(t.get("worker_type") or ""), str(t.get("worker_id") or ""),
                                       t.get("starttime"), t.get("status"))
            if typ not in JOB_TYPES or not isinstance(start, (int, float)) or not isinstance(status, str):
                continue  # not a job we watch, or still running (no status yet)
            cur = newest.get((typ, wid))
            if cur is None or start > cur["start"]:
                newest[(typ, wid)] = {"start": float(start), "status": status}
        failed: list[dict[str, Any]] = []
        for (typ, wid), t in sorted(newest.items()):
            status = t["status"]
            if status == "OK" or status.upper().startswith("WARNINGS") or status.lower() == "unknown":
                continue
            word = TYPE_WORD[typ]
            level = Severity.parse(sev["verify_failed" if typ in VERIFY_TYPES else "task_failed"])
            title = f"{word} {wid}".strip()[:100]
            detail = f"{word} failed {fmt_age(max(0.0, now - t['start']))} ago: {status[:80]}"
            items.append(Item(f"task/{typ}/{wid}", title, level, detail,
                              labels={"kind": "task", "task": typ}))
            failed.append({"name": title, "type": word, "age": max(0.0, now - t["start"])})
        facts["failed_tasks"] = failed[:MAX_LISTED]
        facts["failed_task_count"] = len(failed)
        return Snapshot(items=tuple(items), facts=facts)

    async def _namespaces(self, ctx: Context, store: str) -> list[str]:
        """The root namespace ("") and every namespace below it; only the root on a server without namespaces."""
        found = await self._get(ctx, f"/admin/datastore/{quote(store, safe='')}/namespace", missing_ok=True) or []
        out = {""} | {str(n.get("ns") or "") for n in found if NAMESPACE.match(str(n.get("ns") or ""))}
        return sorted(out)[:MAX_NAMESPACES]

    async def test(self, ctx: Context) -> str:
        n = len(await self._get(ctx, "/status/datastore-usage"))
        return f"connected; {n} datastore{'s' if n != 1 else ''}"


# ---- widgets ------------------------------------------------------------------------------------------------



class SummaryWidget:
    """KPI blocks: datastores, fullest, late backups, failed jobs."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "datastore_count" not in f:
            notice(canvas, view, "no data")
            return
        late, failed = f.get("backups_late", 0), f.get("failed_task_count", 0)
        down = f.get("datastores_unavailable", 0)
        tiles = [Tile("fullest", f"{f.get('fullest_pct', 0):.0f}%", C_RED if down else C_WHITE,
                      f"{down} unavailable" if down else f"{f['datastore_count']} datastores"),
                 Tile("backups", fmt_num(f.get("backup_count", 0)), C_GREEN if not late else C_YELLOW,
                      f"{late} late" if late else "all in time"),
                 Tile("failed jobs", fmt_num(failed), C_RED if failed else C_GREEN,
                      "needs attention" if failed else "none")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class DatastoresWidget:
    """One bar per datastore: how full it is."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        stores = view.facts.get("datastores")
        if not isinstance(stores, list):
            notice(canvas, view, "no data")
            return
        if not stores:
            notice(canvas, view, "no datastores")
            return
        name_w = min(20, max(len(s["name"]) for s in stores))
        texts = ["unavailable" if s.get("level") == "unavailable" else f"{float(s['pct']):3.0f}% of {fmt_bytes(s['total'])}"
                 for s in stores]
        val_w = max(len(t) for t in texts)
        for y, (s, text) in enumerate(zip(stores[: canvas.h], texts)):
            pct = float(s["pct"])
            fg = {"crit": C_RED, "warn": C_YELLOW, "unavailable": C_RED}.get(str(s.get("level")), C_GREEN)
            meter_row(canvas, y, s["name"], pct / 100, text, fg, name_w, val_w)


class BackupsWidget:
    """Newest backup of every group, worst first. Box options ``max`` and ``only_problems``."""

    COLUMNS = (Column("STATE", 5, 10), Column("GROUP", 8, 9, max_width=40), Column("AGE", 6, 3))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = view.facts.get("backups")
        if not isinstance(rows_in, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            rows_in = [b for b in rows_in if b["level"] != "ok"]
        rows_in = sorted(rows_in, key=lambda b: (_RANK.get(b["level"], 9), -(1e12 if b["age"] is None else b["age"])))
        if not rows_in:
            notice(canvas, view, "all backups in time" if view.facts.get("backup_count") else "no backup groups")
            return
        if self.max:
            rows_in = rows_in[: self.max]
        rows = [(Cell(b["level"].upper(), _FG.get(b["level"], C_GREY), True), Cell(b["name"], C_WHITE),
                 Cell("never" if b["age"] is None else fmt_age(b["age"]), C_DIM if b["level"] == "ok" else C_GREY))
                for b in rows_in]
        draw_table(canvas, self.COLUMNS, rows)


PbsPlugin.widgets = {"summary": SummaryWidget, "datastores": DatastoresWidget, "backups": BackupsWidget,
                     "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
DatastoresWidget.size_hints = SizeHints((30, 3), (60, 8), None, "both")
BackupsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
