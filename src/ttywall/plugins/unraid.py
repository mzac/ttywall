"""unraid plugin: array state, disks, parity check and cache usage from the Unraid GraphQL API (docs/plugins/unraid.md).
Read-only: GraphQL needs ``POST``, so the only document ever sent is the fixed query ``QUERY`` below (checked to be a
plain ``query``: no mutation, no subscription), with an API key that has a read role."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile, draw_table,
                                     draw_tiles, fmt_num, notice, read_capped)

MAX_BODY = 4 * 1024 * 1024
MAX_LISTED = 100
# the one document this plugin sends; nothing else is ever put on the wire
QUERY = ("query TtywallArray { array { state capacity { kilobytes { free used total } } "
         "parityCheckStatus { status errors progress running paused correcting } "
         "disks { name device type status temp numErrors fsSize fsFree fsUsed isSpinning } "
         "parities { name device type status temp numErrors isSpinning } "
         "caches { name device type status temp numErrors fsSize fsFree fsUsed isSpinning } } }")
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"array_stopped": "crit", "array_degraded": "crit", "array_rebuilding": "warn",
                     "disk_disabled": "crit", "disk_missing": "crit", "disk_errors": "warn", "disk_hot": "warn",
                     "parity_errors": "warn", "parity_failed": "warn", "cache_full": "warn"}
# array states that are a rebuild in progress, not a failure
REBUILD = {"RECON_DISK", "NEW_ARRAY"}
DISABLED = {"DISK_DSBL", "DISK_DSBL_NEW", "DISK_INVALID", "DISK_NP_DSBL", "DISK_WRONG"}
MISSING = {"DISK_NP_MISSING"}
# slots without a disk are not a problem
EMPTY = {"DISK_NP"}
# words for the disk states (the table and the problem detail)
STATUS_WORDS = {"DISK_OK": "ok", "DISK_NEW": "new", "DISK_DSBL": "disabled", "DISK_DSBL_NEW": "disabled",
                "DISK_INVALID": "invalid", "DISK_NP_DSBL": "disabled", "DISK_WRONG": "wrong",
                "DISK_NP_MISSING": "missing"}


def status_word(status: str) -> str:
    return STATUS_WORDS.get(status) or (status[5:] if status.startswith("DISK_") else status).lower().replace("_", " ")


def fmt_kb(kb: float) -> str:
    v = float(kb) * 1024
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(v) < 1024 or unit == "PiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} PiB"


def _num(v: Any) -> float | None:
    """Unraid sends big numbers as numbers or as numeric strings."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
        return float(v)
    return None


def _text(v: Any, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def _auth_error(errors: list[Any]) -> bool:
    for e in errors:
        if not isinstance(e, Mapping):
            continue
        ext = e.get("extensions") if isinstance(e.get("extensions"), Mapping) else {}
        blob = f"{ext.get('code', '')} {e.get('message', '')}".lower()
        if any(w in blob for w in ("unauthenticated", "unauthorized", "forbidden", "invalid api key", "api key")):
            return True
    return False


class UnraidPlugin(Plugin):
    api = 1
    name = "unraid"
    title = "Unraid"
    category = "storage"
    summary = "Array state, disk status and errors, parity check and cache usage from the Unraid GraphQL API."
    keywords = ("nas", "array", "parity", "cache", "disks", "graphql", "unraid api")
    default_interval = 60.0
    secrets = {"api_key": "Unraid API key with a read-only role (Settings, Management Access, API Keys)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Unraid URL",
                    "description": "e.g. https://tower.example.com (the /graphql path is added)",
                    "x-ttywall": {"order": 1}},
            "warn_cache": {"type": "number", "minimum": 0, "maximum": 100, "default": 90,
                           "title": "Cache warning at (%)", "description": "Per cache pool device",
                           "x-ttywall": {"order": 2}},
            "warn_temp": {"type": "number", "minimum": 0, "maximum": 120, "default": 55,
                          "title": "Disk temperature warning (C)", "description": "0: no temperature check",
                          "x-ttywall": {"order": 3}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": t} for k, d, t in (
                             ("array_stopped", "crit", "array stopped"),
                             ("array_degraded", "crit", "array in another state than started (a disk missing or disabled)"),
                             ("array_rebuilding", "warn", "array rebuilding a disk"),
                             ("disk_disabled", "crit", "a disk is disabled or invalid"),
                             ("disk_missing", "crit", "a disk is missing"),
                             ("disk_errors", "warn", "a disk reports errors"),
                             ("disk_hot", "warn", "a disk is above the temperature warning"),
                             ("parity_errors", "warn", "the parity check found errors"),
                             ("parity_failed", "warn", "the parity check failed"),
                             ("cache_full", "warn", "a cache device is above the warning level"))},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    async def _query(self, ctx: Context, query: str) -> Mapping[str, Any]:
        """POST the fixed query; the data of the answer. Anything but the constant ``QUERY`` is refused."""
        if query is not QUERY or not query.startswith("query ") or re.search(r"\b(mutation|subscription)\b", query):
            raise RuntimeError("request outside the read-only query")
        key = ctx.secret("api_key", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        url = base if base.endswith("/graphql") else f"{base}/graphql"
        async with ctx.http().request("POST", url, data=json.dumps({"query": query}), headers={
                "x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
                allow_redirects=False) as r:
            if r.status in (401, 403):
                raise AuthError(f"Unraid rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Unraid answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Unraid answer")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise ValueError("Unraid answered non-JSON") from None
        if not isinstance(doc, dict):
            raise ValueError("unexpected answer from Unraid")
        errors = doc.get("errors")
        if isinstance(errors, list) and errors:
            if _auth_error(errors):
                raise AuthError("Unraid rejected the API key or its role")
            first = errors[0].get("message") if isinstance(errors[0], Mapping) else ""
            raise ValueError(f"Unraid GraphQL error: {_text(first, 100)}")
        data = doc.get("data")
        if not isinstance(data, Mapping) or not isinstance(data.get("array"), Mapping):
            raise ValueError("unexpected answer from Unraid")
        return data["array"]

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        warn_cache = float(cfg.get("warn_cache", 90))
        warn_temp = float(cfg.get("warn_temp", 55))
        arr = await self._query(ctx, QUERY)
        items: list[Item] = []

        state = str(arr.get("state") or "UNKNOWN").upper()
        if state == "STARTED":
            level, detail = Severity.OK, "array started"
        elif state == "STOPPED":
            level, detail = Severity.parse(sev["array_stopped"]), "array stopped"
        elif state in REBUILD:
            level, detail = Severity.parse(sev["array_rebuilding"]), f"array {state.lower().replace('_', ' ')}"
        else:
            level, detail = Severity.parse(sev["array_degraded"]), f"array state {state.lower().replace('_', ' ')}"
        items.append(Item("array", "array", level, detail, labels={"kind": "array", "state": state.lower()}))

        disks: list[dict[str, Any]] = []
        groups = (("disks", "data"), ("parities", "parity"), ("caches", "cache"))
        for field, default_type in groups:
            raw_list = arr.get(field)
            for n, d in enumerate(raw_list if isinstance(raw_list, list) else []):
                if not isinstance(d, Mapping):
                    continue
                status = str(d.get("status") or "").upper()
                # an empty slot is skipped; a slot without a name only when it is not a problem
                if status in EMPTY or (not (d.get("name") or d.get("device")) and status not in DISABLED | MISSING):
                    continue
                name = _text(d.get("name") or d.get("device"), 40) or f"{default_type}{n}"
                temp = _num(d.get("temp"))
                errs = int(_num(d.get("numErrors")) or 0)
                size, used = _num(d.get("fsSize")), _num(d.get("fsUsed"))
                if size is None or used is None:
                    free = _num(d.get("fsFree"))
                    used = size - free if size is not None and free is not None else None
                pct = round(used / size * 100, 1) if size and used is not None and size > 0 else None
                level, why = Severity.OK, []
                if status in DISABLED:
                    level, why = Severity.parse(sev["disk_disabled"]), [status_word(status)]
                elif status in MISSING:
                    level, why = Severity.parse(sev["disk_missing"]), ["missing"]
                if errs > 0:
                    why.append(f"{errs} errors")
                    level = max(level, Severity.parse(sev["disk_errors"]))
                if warn_temp and temp is not None and temp >= warn_temp:
                    why.append(f"{temp:.0f} C")
                    level = max(level, Severity.parse(sev["disk_hot"]))
                if default_type == "cache" and pct is not None and pct >= warn_cache:
                    why.append(f"{pct:.0f}% full")
                    level = max(level, Severity.parse(sev["cache_full"]))
                key = f"{default_type}/{name}"
                items.append(Item(key, f"{default_type}: {name}", level,
                                  ", ".join(why) or (f"{pct:.0f}% of {fmt_kb(size or 0)}" if pct is not None else "ok"),
                                  labels={"kind": "disk", "type": default_type, "status": status.lower()}))
                disks.append({"name": name, "type": default_type, "status": status, "temp": temp, "errors": errs,
                              "pct": pct, "size": size or 0, "level": level.name.lower(),
                              "spinning": d.get("isSpinning") if isinstance(d.get("isSpinning"), bool) else None})

        pc = arr.get("parityCheckStatus") if isinstance(arr.get("parityCheckStatus"), Mapping) else {}
        pc_status = str(pc.get("status") or "").upper()
        pc_errors = int(_num(pc.get("errors")) or 0)
        pc_running = bool(pc.get("running")) or pc_status in ("RUNNING", "PAUSED")
        pc_progress = _num(pc.get("progress"))
        if pc_status == "FAILED":
            items.append(Item("parity", "parity check", Severity.parse(sev["parity_failed"]), "parity check failed",
                              labels={"kind": "parity"}))
        elif pc_errors > 0:
            items.append(Item("parity", "parity check", Severity.parse(sev["parity_errors"]),
                              f"parity check found {pc_errors} errors", labels={"kind": "parity"}))
        elif pc_status:
            word = "paused" if pc_status == "PAUSED" or pc.get("paused") is True else "running"
            items.append(Item("parity", "parity check", Severity.OK,
                              f"{word} {pc_progress:.0f}%" if pc_running and pc_progress is not None
                              else pc_status.lower().replace("_", " "), labels={"kind": "parity"}))

        cap = ((arr.get("capacity") or {}).get("kilobytes") if isinstance(arr.get("capacity"), Mapping) else None) or {}
        total, used_kb = _num(cap.get("total")), _num(cap.get("used"))
        array_pct = round(used_kb / total * 100, 1) if total and used_kb is not None and total > 0 else None
        caches = [d for d in disks if d["type"] == "cache" and d["pct"] is not None]
        facts: dict[str, Any] = {
            "state": state.lower(), "started": state == "STARTED", "disks": disks[:MAX_LISTED],
            "disk_count": len(disks), "disks_bad": sum(1 for d in disks if d["level"] in ("warn", "crit")),
            "array_pct": array_pct, "array_size": total or 0, "cache_pct": max((d["pct"] for d in caches), default=None), "warn_cache": warn_cache,
            "parity_status": pc_status.lower(), "parity_errors": pc_errors, "parity_running": pc_running,
            "parity_progress": pc_progress}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        arr = await self._query(ctx, QUERY)
        return f"connected; array {str(arr.get('state') or 'unknown').lower()}"


# ---- widgets ------------------------------------------------------------------------------------------------

class SummaryWidget:
    """KPI blocks: array state, disks with problems, parity check, cache."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "state" not in f:
            notice(canvas, view, "no data")
            return
        bad = f.get("disks_bad", 0)
        pc = f.get("parity_status", "")
        if f.get("parity_running") and f.get("parity_progress") is not None:
            pc_text, pc_fg = f"{f['parity_progress']:.0f}%", C_YELLOW
        else:
            pc_text, pc_fg = (pc.replace("_", " ") or "n/a"), C_RED if f.get("parity_errors") or pc == "failed" else C_GREEN
        cache = f.get("cache_pct")
        tiles = [Tile("array", f["state"].replace("_", " "), C_GREEN if f.get("started") else C_RED,
                      f"{f.get('array_pct'):.0f}% used" if f.get("array_pct") is not None else ""),
                 Tile("disks", fmt_num(f.get("disk_count", 0)), C_RED if bad else C_GREEN,
                      f"{bad} with problems" if bad else "all fine"),
                 Tile("parity check", pc_text[:12], pc_fg, f"{f.get('parity_errors', 0)} errors"),
                 Tile("cache", f"{cache:.0f}%" if cache is not None else "n/a",
                      C_YELLOW if cache is not None and cache >= f.get("warn_cache", 90) else C_WHITE, "fullest device")]
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class DisksWidget:
    """A table of the disks: name, type, status, temperature, errors, usage. Option ``only_problems``."""
    COLUMNS = (Column("DISK", 4, 10), Column("TYPE", 6, 6), Column("STATUS", 6, 8), Column("TEMP", 4, 5),
               Column("ERR", 3, 4), Column("USED", 4, 6))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.only_problems = bool((options or {}).get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        disks = view.facts.get("disks")
        if not isinstance(disks, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            disks = [d for d in disks if d["level"] in ("warn", "crit")]
        if not disks:
            notice(canvas, view, "no disks" if not self.only_problems else "no disk problems")
            return
        rows = []
        for d in disks:
            fg = C_RED if d["level"] == "crit" else C_YELLOW if d["level"] == "warn" else C_WHITE
            rows.append((Cell(d["name"], fg), Cell(d["type"], C_GREY), Cell(status_word(d["status"]), fg),
                         Cell(f"{d['temp']:.0f}C" if d["temp"] is not None else "", fg),
                         Cell(str(d["errors"]) if d["errors"] else "", C_RED),
                         Cell(f"{d['pct']:.0f}%" if d["pct"] is not None else "", C_WHITE)))
        draw_table(canvas, self.COLUMNS, rows, gap=1 if canvas.w < 50 else 2)


UnraidPlugin.widgets = {"summary": SummaryWidget, "disks": DisksWidget, "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((28, 6), (60, 10), (100, 20), "both")
DisksWidget.size_hints = SizeHints((32, 6), (70, 16), None, "both")
