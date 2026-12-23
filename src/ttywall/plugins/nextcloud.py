"""nextcloud plugin: server information from the serverinfo app (docs/plugins/nextcloud.md).

Read-only: one ``GET /ocs/v2.php/apps/serverinfo/api/v1/info?format=json`` per poll. Sign in with the serverinfo
token (``NC-Token``, read-only, made with ``occ config:app:set serverinfo token --value ...``) or with an
administrator's app password (HTTP Basic). Nothing is ever changed in Nextcloud.
"""

from __future__ import annotations

import base64
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_YELLOW, KpiTile, ProblemsWidget, draw_tile_grid,
                                     fmt_num, meter_row, notice, threshold_severity)

PATH = "/ocs/v2.php/apps/serverinfo/api/v1/info"
GB = 1024 ** 3


def _num(v: Any) -> float:
    """A non-negative number from the answer; anything else counts as 0 (strings like "12" are accepted)."""
    if isinstance(v, bool):
        return 0.0
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.0
    return n if n >= 0 and n == n and n != float("inf") else 0.0


def _text(v: Any, n: int = 40) -> str:
    """Text from the server is untrusted: printable characters only, shortened."""
    return "".join(c for c in str(v) if c.isprintable())[:n]


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def fmt_bytes(n: float) -> str:
    for div, suf in ((1024 ** 4, "TB"), (GB, "GB"), (1024 ** 2, "MB"), (1024, "kB")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + " " + suf
    return f"{n:.0f} B"


class NextcloudPlugin(Plugin):
    api = 1
    name = "nextcloud"
    title = "Nextcloud"
    category = "storage"
    summary = "Free storage, active users, updates and load from the Nextcloud serverinfo app."
    keywords = ('cloud', 'files', 'storage', 'users', 'serverinfo')
    default_interval = 300.0
    secrets = {"token": "Serverinfo token (NC-Token; read-only), or leave empty and use an app password",
               "app_password": "App password of the administrator named in Username (instead of the token)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Nextcloud URL",
                    "description": "Base URL, e.g. https://cloud.example.com (add the sub-path if Nextcloud lives in one)",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "Username",
                         "description": "Administrator for the app password; not needed with the serverinfo token",
                         "x-ttywall": {"order": 2}},
            "free_warn_gb": {"type": "number", "minimum": 0, "maximum": 1000000, "default": 10,
                             "title": "Free space warning (GB)",
                             "description": "Warning when the data directory has less free space than this (0: off)",
                             "x-ttywall": {"order": 3}},
            "free_crit_gb": {"type": "number", "minimum": 0, "maximum": 1000000, "default": 2,
                             "title": "Free space critical (GB)",
                             "description": "Critical below this (0: off)", "x-ttywall": {"order": 4}},
            "updates": {"type": "boolean", "default": True, "title": "Show updates as info",
                        "description": "A Nextcloud or app update that is available is an info item",
                        "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    async def _info(self, ctx: Context) -> dict[str, Any]:
        token = ctx.secret("token")
        user = str(ctx.config.get("username") or "")
        pw = ctx.secret("app_password")
        headers = {"Accept": "application/json", "OCS-APIRequest": "true"}
        if token:
            headers["NC-Token"] = token
        elif user and pw:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        else:
            raise AuthError("set the serverinfo token, or a username with an app password")
        base = str(ctx.config["url"]).rstrip("/")
        # serverinfo leaves out the app and update parts unless asked (skipApps/skipUpdate default to true since
        # Nextcloud 25); older versions ignore the parameters. Without updates shown there is no need to ask.
        skip = "false" if ctx.config.get("updates", True) else "true"
        params = {"format": "json", "skipApps": skip, "skipUpdate": skip}
        async with ctx.http().get(f"{base}{PATH}", params=params, headers=headers) as r:
            if r.status in (401, 403, 997):
                raise AuthError(f"Nextcloud rejected the credentials (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Nextcloud answered HTTP {r.status}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("Nextcloud answered non-JSON") from None
        ocs = _dict(body.get("ocs")) if isinstance(body, dict) else {}
        code = _dict(ocs.get("meta")).get("statuscode")
        if code in (401, 403, 997):
            raise AuthError(f"Nextcloud rejected the credentials (status {code})")
        data = ocs.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("nextcloud"), dict):
            raise ValueError("unexpected answer from Nextcloud")
        return data

    async def poll(self, ctx: Context) -> Snapshot:
        return self._build(ctx, await self._info(ctx))

    def _build(self, ctx: Context, data: Mapping[str, Any]) -> Snapshot:
        nc = _dict(data.get("nextcloud"))
        system, storage, shares = _dict(nc.get("system")), _dict(nc.get("storage")), _dict(nc.get("shares"))
        srv, active = _dict(data.get("server")), _dict(data.get("activeUsers"))
        php, db = _dict(srv.get("php")), _dict(srv.get("database"))
        apps = _dict(system.get("apps"))
        warn_gb = float(ctx.config.get("free_warn_gb", 10) or 0)
        crit_gb = float(ctx.config.get("free_crit_gb", 2) or 0)
        items: list[Item] = []
        free = system.get("freespace")
        free_b = _num(free)
        has_free = isinstance(free, (int, float)) and not isinstance(free, bool) and free >= 0
        if has_free:
            sev = threshold_severity(free_b, warn_gb * GB or None, crit_gb * GB or None, "below")
            items.append(Item("storage/free", "Nextcloud free space", sev,
                              f"{fmt_bytes(free_b)} free" if sev is Severity.OK else f"only {fmt_bytes(free_b)} free",
                              labels={"kind": "storage"}))
        version = _text(system.get("version"), 20)
        app_updates = int(_num(apps.get("num_updates_available")))
        core = _dict(system.get("update"))
        core_new = _text(core.get("version") or core.get("available_version") or "", 20) if core.get("available") else ""
        if ctx.config.get("updates", True):
            if core.get("available"):
                items.append(Item("update/core", "Nextcloud update", Severity.INFO,
                                  f"{core_new} available" if core_new else "update available", labels={"kind": "update"}))
            if app_updates:
                items.append(Item("update/apps", "Nextcloud app updates", Severity.INFO,
                                  f"{app_updates} app update{'s' if app_updates != 1 else ''} available",
                                  labels={"kind": "update"}))
        load = system.get("cpuload")
        load3 = [round(_num(x), 2) for x in load[:3]] if isinstance(load, list) else []
        mem_t, mem_f = _num(system.get("mem_total")) * 1024, _num(system.get("mem_free")) * 1024
        swap_t, swap_f = _num(system.get("swap_total")) * 1024, _num(system.get("swap_free")) * 1024
        facts = {
            "version": version, "free_bytes": free_b if has_free else None,
            "free_gb": round(free_b / GB, 2) if has_free else None,
            "update_available": bool(core.get("available")), "update_version": core_new,
            "app_updates": app_updates, "apps_installed": int(_num(apps.get("num_installed"))),
            "users": int(_num(storage.get("num_users"))), "files": int(_num(storage.get("num_files"))),
            "storages": int(_num(storage.get("num_storages"))), "shares": int(_num(shares.get("num_shares"))),
            "active_5m": int(_num(active.get("last5minutes"))), "active_1h": int(_num(active.get("last1hour"))),
            "active_24h": int(_num(active.get("last24hours"))),
            "load": load3, "mem_total": mem_t, "mem_free": mem_f, "swap_total": swap_t, "swap_free": swap_f,
            "php": _text(php.get("version"), 20), "database": _text(db.get("type"), 20),
            "database_version": _text(db.get("version"), 20), "database_bytes": _num(db.get("size")),
            "webserver": _text(srv.get("webserver"), 40),
        }
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        data = await self._info(ctx)
        v = _text(_dict(_dict(data.get("nextcloud")).get("system")).get("version"), 20)
        return f"connected; Nextcloud {v}" if v else "connected"


# ---- widgets ---------------------------------------------------------------------------------------------------

class SummaryWidget:
    """KPI tiles: active users, free space, users, files, updates. Options ``size`` (auto|small|big)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.size = str((options or {}).get("size") or "auto")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "users" not in f:
            notice(canvas, view, "no data")
            return
        sev = {i.key: i.severity for i in view.items}.get("storage/free", Severity.OK)
        fg = C_RED if sev is Severity.CRIT else C_YELLOW if sev is Severity.WARN else C_GREEN
        free = f.get("free_bytes")
        n = f["app_updates"] + (1 if f["update_available"] else 0)
        tiles = [KpiTile("free space", fmt_bytes(free) if free is not None else "?", fg),
                 KpiTile("active 24h", str(f["active_24h"]), number=str(f["active_24h"])),
                 KpiTile("users", str(f["users"]), number=str(f["users"])),
                 KpiTile("updates", str(n), C_CYAN if n else C_GREEN, number=str(n)),
                 KpiTile("active 5 min", str(f["active_5m"]), number=str(f["active_5m"])),
                 KpiTile("files", fmt_num(f["files"]))]
        draw_tile_grid(canvas, tiles, min_w=14, size=self.size)


class SystemWidget:
    """Version line, memory and swap meters, load, database and PHP."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "users" not in f:
            notice(canvas, view, "no data")
            return
        y = 0
        head = f"Nextcloud {f['version']}".strip()
        if f.get("update_available"):
            head += f"  update {f['update_version']}".rstrip()
        canvas.text_ellipsis(0, y, head, canvas.w, C_GREY)
        y += 1
        for name, tot, fr in (("memory", f["mem_total"], f["mem_free"]), ("swap", f["swap_total"], f["swap_free"])):
            if tot > 0 and y < canvas.h:
                used = tot - fr
                frac = used / tot
                fg = C_RED if frac >= 0.95 else C_YELLOW if frac >= 0.85 else C_GREEN
                meter_row(canvas, y, name, frac, f"{fmt_bytes(used)} / {fmt_bytes(tot)}", fg, 7)
                y += 1
        if f["load"] and y < canvas.h:
            canvas.text_ellipsis(0, y, "load " + " ".join(f"{x:.2f}" for x in f["load"]), canvas.w, C_GREY)
            y += 1
        if y < canvas.h and (f["database"] or f["php"]):
            db = f"{f['database']} {fmt_bytes(f['database_bytes'])}" if f["database"] else ""
            canvas.text_ellipsis(0, y, "  ".join(p for p in (db, f"php {f['php']}" if f["php"] else "") if p),
                                 canvas.w, C_DIM)


NextcloudPlugin.widgets = {"summary": SummaryWidget, "system": SystemWidget, "problems": ProblemsWidget}

SummaryWidget.size_hints = SizeHints((28, 6), (60, 9), (120, 30), "both")
SystemWidget.size_hints = SizeHints((32, 4), (50, 6), (100, 12), "both")
