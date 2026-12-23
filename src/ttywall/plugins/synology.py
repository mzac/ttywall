"""synology plugin: Synology DSM volumes, disks, SMART state, system health and updates (docs/plugins/synology.md).

Read-only: only ``GET`` requests to the DSM Web API. ``SYNO.API.Auth`` ``login`` opens a session (a read of a session,
not of the NAS configuration) and ``logout`` closes it at the end of every poll; the other calls are
``SYNO.Storage.CGI.Storage load_info``, ``SYNO.Core.System info``, ``SYNO.Core.System.Utilization get`` and
``SYNO.Core.Upgrade.Server check`` (at most every 6 hours) and ``SYNO.Backup.Task list`` (Hyper Backup). Nothing is
ever set, repaired, scrubbed, backed up or upgraded.
"""

from __future__ import annotations

import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_GREEN, C_GREY, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, Cell, ProblemsWidget, draw_table,
                                     fmt_age, meter_row, notice, threshold_severity, private_url)

SEVERITY_DEFAULTS = {"volume_degraded": "warn", "volume_crashed": "crit", "disk_warning": "warn", "disk_failing": "crit",
                     "update": "info", "backup_failed": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
_BY_LABEL = {s.label: s for s in Severity}
# login errors that mean "the NAS refused this account": 400 wrong name or password, 401 disabled, 402 no permission,
# 403 a 2-step code is needed, 404 the code failed, 406 2-step verification is enforced
_LOGIN_AUTH = {400, 401, 402, 403, 404, 406}
_NO_PERMISSION = {105, 106, 119}
_VOLUME_OK = {"normal"}
_VOLUME_CRASHED = {"crashed", "failed", "failing"}
_DISK_OK = {"normal", "initialized", "not_use", "unused"}
_DISK_FAILING = {"critical", "failing", "crashed", "failed", "bad"}
_SMART_OK = {"normal", "safe", "good", ""}
_SMART_FAILING = {"failing", "critical", "failed", "bad"}
# Hyper Backup ``last_bkp_result``: finished, never run or running now are fine; a failure or a partial backup is not
_BACKUP_OK = {"done", "none", "", "backingup", "preparing", "waiting", "resuming", "detecting", "version_deleting"}
_BACKUP_FAILED = {"fail", "failed", "error", "partial"}
UPDATE_EVERY = 6 * 3600.0  # the update check makes the NAS ask Synology: not on every poll
_BACKUP_ADDITIONAL = '["last_bkp_time","next_bkp_time","last_bkp_result"]'


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError("number expected") from None


def _uptime(v: Any) -> float | None:
    """DSM sends ``up_time`` as "hours:minutes:seconds" (hours may exceed 24) or as seconds."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str) and v.count(":") == 2:
        h, m, sec = (int(x) for x in v.split(":"))
        return float(h * 3600 + m * 60 + sec)
    return None


def _dict(v: Any, what: str) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise ValueError(f"{what}: object expected")
    return v


def _rows(v: Any, what: str) -> list[dict[str, Any]]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(r, dict) for r in v):
        raise ValueError(f"{what}: list of objects expected")
    return v


def _word(v: Any) -> str:
    return str(v or "").strip().lower()


class SynologyPlugin(Plugin):
    api = 1
    name = "synology"
    title = "Synology DSM"
    category = "storage"
    summary = "Synology NAS volumes, disks, SMART state, temperature and pending updates."
    keywords = ("nas", "dsm", "diskstation", "raid", "smart", "volume", "disk", "storage")
    default_interval = 60.0
    secrets = {"password": "Password of the DSM account"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url", "username"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "DSM URL",
                    "description": "Base URL of DSM, e.g. https://nas1.example.net:5001",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "User name",
                         "description": "A dedicated DSM account without 2-step verification (see the plugin page)",
                         "x-ttywall": {"order": 2}},
            "updates": {"type": "boolean", "default": True, "title": "Pending DSM update",
                        "description": "Show an item when DSM reports a newer version (the NAS asks Synology)",
                        "x-ttywall": {"order": 3}},
            "usage": {"type": "boolean", "default": True, "title": "CPU and memory",
                      "description": "Read the current CPU and memory use", "x-ttywall": {"order": 4}},
            "backups": {"type": "boolean", "default": True, "title": "Hyper Backup tasks",
                        "description": "Show the result of each Hyper Backup task (skipped when Hyper Backup is not installed)",
                        "x-ttywall": {"order": 5}},
            "volume_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 85, "title": "Volume full warning at",
                            "x-ttywall": {"order": 6, "unit": "%", "advanced": True}},
            "volume_crit": {"type": "number", "minimum": 0, "maximum": 100, "default": 95, "title": "Volume full critical at",
                            "x-ttywall": {"order": 7, "unit": "%", "advanced": True}},
            "disk_temp_warn": {"type": "number", "default": 55, "title": "Disk temperature warning at",
                               "x-ttywall": {"order": 8, "unit": "C", "advanced": True}},
            "disk_temp_crit": {"type": "number", "default": 65, "title": "Disk temperature critical at",
                               "x-ttywall": {"order": 9, "unit": "C", "advanced": True}},
            "temp_warn": {"type": "number", "default": 70, "title": "System temperature warning at",
                          "x-ttywall": {"order": 10, "unit": "C", "advanced": True}},
            "temp_crit": {"type": "number", "default": 85, "title": "System temperature critical at",
                          "x-ttywall": {"order": 11, "unit": "C", "advanced": True}},
            "cpu_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 90, "title": "CPU warning at",
                         "x-ttywall": {"order": 12, "unit": "%", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 13, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._upgrade: Any = None
        self._upgrade_at: float | None = None  # monotonic time of the last answered update check

    # ---- requests -----------------------------------------------------------------------------------------

    async def _call(self, ctx: Context, path: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        base = str(ctx.config["url"]).rstrip("/")
        with private_url("DSM"):  # the query holds the password or the session id
            async with ctx.http().get(f"{base}/webapi/{path}", params=dict(params), headers={"Accept": "application/json"}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"DSM rejected the request (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"DSM answered HTTP {r.status}")
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise ValueError("DSM answered non-JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("success"), bool):
            raise ValueError("unexpected answer from DSM")
        return body

    @staticmethod
    def _code(body: Mapping[str, Any]) -> int:
        err = body.get("error")
        code = err.get("code") if isinstance(err, dict) else None
        return code if isinstance(code, int) and not isinstance(code, bool) else -1

    async def _login(self, ctx: Context) -> str:
        pw = ctx.secret("password", required=True) or ""
        body = await self._call(ctx, "auth.cgi", {
            "api": "SYNO.API.Auth", "version": "3", "method": "login", "account": str(ctx.config["username"]),
            "passwd": pw, "session": "ttywall", "format": "sid"})
        if not body["success"]:
            code = self._code(body)
            if code in _LOGIN_AUTH:
                hint = " (2-step verification is on for this account)" if code in (403, 404, 406) else ""
                raise AuthError(f"DSM rejected the login (error {code}){hint}; check the user name, the password "
                                "and that the account may use DSM")
            raise ConnectionError(f"DSM refused the login (error {code})")
        sid = (body.get("data") or {}).get("sid") if isinstance(body.get("data"), dict) else None
        if not isinstance(sid, str) or not sid:
            raise ValueError("DSM answered no session")
        return sid

    async def _logout(self, ctx: Context, sid: str) -> None:
        try:
            await self._call(ctx, "auth.cgi", {"api": "SYNO.API.Auth", "version": "3", "method": "logout",
                                                "session": "ttywall", "_sid": sid})
        except Exception:  # the session expires by itself; a failed logout must not hide the data
            pass

    async def _get(self, ctx: Context, sid: str, api: str, method: str, version: int, optional: bool = False,
                   **extra: str) -> Any:
        body = await self._call(ctx, "entry.cgi", {"api": api, "version": str(version), "method": method,
                                                    "_sid": sid, **extra})
        if body["success"]:
            return body.get("data")
        code = self._code(body)
        if optional:
            return None  # not available on this model or DSM version, or not permitted
        if code in _NO_PERMISSION:
            raise AuthError(f"DSM denied {api} (error {code}): the account needs to be in the administrators group "
                            "to read storage information")
        raise ConnectionError(f"DSM answered error {code} for {api}")

    async def poll(self, ctx: Context) -> Snapshot:
        sid = await self._login(ctx)
        try:
            storage = await self._get(ctx, sid, "SYNO.Storage.CGI.Storage", "load_info", 1)
            system = await self._get(ctx, sid, "SYNO.Core.System", "info", 3)
            usage = (await self._get(ctx, sid, "SYNO.Core.System.Utilization", "get", 1, optional=True, type="current")
                     if ctx.config.get("usage", True) else None)
            upgrade = await self._update_check(ctx, sid) if ctx.config.get("updates", True) else None
            backups = (await self._get(ctx, sid, "SYNO.Backup.Task", "list", 1, optional=True,
                                       additional=_BACKUP_ADDITIONAL)
                       if ctx.config.get("backups", True) else None)
        finally:
            await self._logout(ctx, sid)
        try:
            return self._build(ctx, storage, system, usage, upgrade, backups)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from DSM ({type(e).__name__})") from None

    async def _update_check(self, ctx: Context, sid: str) -> Any:
        """``SYNO.Core.Upgrade.Server check`` makes the NAS ask Synology's update server: once, then at most every
        ``UPDATE_EVERY`` seconds (the last answer is kept in memory in between)."""
        now = time.monotonic()
        if self._upgrade_at is not None and now - self._upgrade_at < UPDATE_EVERY:
            return self._upgrade
        upgrade = await self._get(ctx, sid, "SYNO.Core.Upgrade.Server", "check", 1, optional=True)
        if upgrade is not None:
            self._upgrade, self._upgrade_at = upgrade, now
        return upgrade

    # ---- building -----------------------------------------------------------------------------------------

    def _build(self, ctx: Context, storage: Any, system: Any, usage: Any, upgrade: Any, backups: Any = None) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        storage, system = _dict(storage, "storage"), _dict(system, "system")
        items: list[Item] = []
        facts: dict[str, Any] = {"kind": "synology", "model": str(system.get("model") or "")[:40],
                                 "version": str(system.get("firmware_ver") or "")[:40],
                                 "uptime": _uptime(system.get("up_time"))}

        temp = _num(system.get("sys_temp", system.get("temperature")))
        facts["temperature"] = temp
        if temp is not None:
            s = threshold_severity(temp, float(cfg.get("temp_warn", 70)), float(cfg.get("temp_crit", 85)))
            if system.get("temperature_warn") is True and s < Severity.WARN:
                s = Severity.WARN  # DSM's own over-temperature flag
            items.append(Item("temp", "temperature", s, f"{temp:.0f} C", labels={"kind": "temperature"}))

        vol_ok = vol_bad = 0
        used_max = None
        for v in _rows(storage.get("volumes"), "volumes"):
            vid = str(v["id"])
            status = _word(v.get("status"))
            size = v.get("size") if isinstance(v.get("size"), dict) else {}
            total, used = _num(size.get("total")), _num(size.get("used"))
            pct = round(100.0 * used / total, 1) if total and used is not None else None
            if pct is not None:
                used_max = pct if used_max is None else max(used_max, pct)
            notes: list[str] = []
            if status in _VOLUME_OK:
                s = Severity.OK
            elif status in _VOLUME_CRASHED:
                s = Severity.parse(sev["volume_crashed"])
                notes.append(status)
            else:
                s = Severity.parse(sev["volume_degraded"])
                notes.append(status or "unknown state")
            if pct is not None:
                full = threshold_severity(pct, float(cfg.get("volume_warn", 85)), float(cfg.get("volume_crit", 95)))
                if full > Severity.OK:
                    notes.append("nearly full")
                s = max(s, full)
            state = ", ".join(notes) or "normal"
            detail = state + (f", {pct:.0f}% used" if pct is not None else "")
            vol_ok, vol_bad = (vol_ok + 1, vol_bad) if s < Severity.WARN else (vol_ok, vol_bad + 1)
            title = str(v.get("desc") or v.get("vol_path") or vid)[:30]
            items.append(Item(f"volume/{vid}", title, s, detail,
                              labels={"kind": "volume", "used_pct": "" if pct is None else str(pct), "state": status,
                                      "note": state}))
        for p in _rows(storage.get("storagePools"), "storage pools"):
            pid, status = str(p["id"]), _word(p.get("status"))
            if status in _VOLUME_OK:
                s = Severity.OK
            elif status in _VOLUME_CRASHED:
                s = Severity.parse(sev["volume_crashed"])
            else:
                s = Severity.parse(sev["volume_degraded"])
            items.append(Item(f"pool/{pid}", str(p.get("desc") or pid)[:30], s, status or "unknown state",
                              labels={"kind": "pool", "state": status, "note": status or "unknown state"}))

        disk_ok = disk_bad = 0
        hottest = None
        for d in _rows(storage.get("disks"), "disks"):
            did = str(d["id"])
            status, smart = _word(d.get("status")), _word(d.get("smart_status"))
            t = _num(d.get("temp"))
            if t is not None:
                hottest = t if hottest is None else max(hottest, t)
            notes: list[str] = []
            s = Severity.OK
            if status in _DISK_FAILING or smart in _SMART_FAILING:
                s = Severity.parse(sev["disk_failing"])
                notes.append(status if status in _DISK_FAILING else f"SMART {smart}")
            elif status not in _DISK_OK or smart not in _SMART_OK:
                s = Severity.parse(sev["disk_warning"])
                notes.append(status if status not in _DISK_OK else f"SMART {smart}")
            if d.get("exceed_bad_sector_thr") is True or d.get("below_remain_life_thr") is True:
                s = max(s, Severity.parse(sev["disk_warning"]))
                notes.append("bad sectors" if d.get("exceed_bad_sector_thr") is True else "worn out")
            if t is not None:
                ts = threshold_severity(t, float(cfg.get("disk_temp_warn", 55)), float(cfg.get("disk_temp_crit", 65)))
                if ts > Severity.OK:
                    notes.append("hot")
                s = max(s, ts)
            if s < Severity.WARN:
                disk_ok += 1
            else:
                disk_bad += 1
            detail = ", ".join(notes) if notes else "normal"
            items.append(Item(f"disk/{did}", str(d.get("name") or did)[:20], s, detail,
                              labels={"kind": "disk", "model": str(d.get("model") or "").strip()[:30],
                                      "temp": "" if t is None else f"{t:.0f}", "smart": smart or "-"}))

        cpu = mem = None
        if isinstance(usage, dict):
            c = usage.get("cpu")
            if isinstance(c, dict):
                parts = [_num(c.get(k)) for k in ("user_load", "system_load", "other_load")]
                cpu = float(sum(p for p in parts if p is not None)) if any(p is not None for p in parts) else None
            m = usage.get("memory")
            if isinstance(m, dict):
                mem = _num(m.get("real_usage"))
        facts.update(cpu=cpu, mem=mem)
        if cpu is not None:
            s = threshold_severity(cpu, float(cfg.get("cpu_warn", 90)), None)
            items.append(Item("cpu", "CPU", s, f"{cpu:.0f}%", labels={"kind": "cpu"}))

        update = None
        if isinstance(upgrade, dict):
            u = upgrade.get("update") if isinstance(upgrade.get("update"), dict) else upgrade
            update = u.get("available") is True
            if update:
                ver = str(u.get("version") or u.get("version_string") or "")[:30]
                items.append(Item("update", "DSM update", Severity.parse(sev["update"]),
                                  f"{ver} available" if ver else "available", labels={"kind": "update"}))
        bk_ok = bk_failed = None
        if isinstance(backups, dict):
            bk_ok = bk_failed = 0
            for t in _rows(backups.get("task_list"), "backup tasks"):
                tid = str(t["task_id"])
                result = _word(t.get("last_bkp_result"))
                if result in _BACKUP_OK:
                    s = Severity.OK
                elif result in _BACKUP_FAILED:
                    s = Severity.parse(sev["backup_failed"])
                else:
                    s = Severity.INFO  # cancelled, suspended or a word this plugin does not know: shown, not alarming
                if s < Severity.WARN:
                    bk_ok += 1
                else:
                    bk_failed += 1
                when = str(t.get("last_bkp_time") or "")[:20]
                detail = ("last backup " + (result or "none")) + (f" at {when}" if when else "")
                items.append(Item(f"backup/{tid}", str(t.get("name") or tid)[:30], s, detail,
                                  labels={"kind": "backup", "result": result or "none"}))
        facts.update(update_available=update, backups_ok=bk_ok, backups_failed=bk_failed, volumes_ok=vol_ok, volumes_bad=vol_bad, disks_ok=disk_ok,
                     disks_bad=disk_bad, disk_temp=hottest, volume_used=used_max)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        sid = await self._login(ctx)
        try:
            s = await self._get(ctx, sid, "SYNO.Core.System", "info", 3)
        finally:
            await self._logout(ctx, sid)
        s = _dict(s, "system")
        ver = str(s.get("firmware_ver", "?"))[:30]
        return f"connected; {str(s.get('model', '?'))[:30]}, {ver if ver.startswith('DSM') else 'DSM ' + ver}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _sev_cell(i: Item) -> Cell:
    return Cell(SEV_WORD.get(i.severity, "?"), SEV_FG.get(i.severity, C_GREY), i.severity >= Severity.WARN)


class HealthWidget:
    """CPU and memory meters, temperature, counts of volumes and disks, update, model and DSM version."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "volumes_ok" not in f:
            notice(canvas, view, "no data")
            return
        y = 0
        for label, v, fg in (("cpu", f.get("cpu"), SEV_FG[threshold_severity(f.get("cpu") or 0, 90, None)]),
                             ("mem", f.get("mem"), SEV_FG[threshold_severity(f.get("mem") or 0, 90, None)])):
            if v is not None and y < canvas.h:
                meter_row(canvas, y, label, v / 100.0, f"{v:.0f}%", fg, 5, 4)
                y += 1
        lines: list[tuple[str, int]] = []
        bad = f.get("volumes_bad", 0)
        lines.append((f"volumes {f.get('volumes_ok', 0)} ok, {bad} bad"
                      + (f", max {f['volume_used']:.0f}% used" if f.get("volume_used") is not None else ""),
                      C_YELLOW if bad else C_GREEN))
        bad = f.get("disks_bad", 0)
        lines.append((f"disks {f.get('disks_ok', 0)} ok, {bad} bad"
                      + (f", hottest {f['disk_temp']:.0f} C" if f.get("disk_temp") is not None else ""),
                      C_YELLOW if bad else C_GREEN))
        if f.get("backups_ok") is not None:
            bad = f.get("backups_failed") or 0
            lines.append((f"backups {f['backups_ok']} ok, {bad} failed", C_YELLOW if bad else C_GREEN))
        if f.get("temperature") is not None:
            lines.append((f"temperature {f['temperature']:.0f} C", C_WHITE))
        if f.get("update_available"):
            lines.append(("DSM update available", C_YELLOW))
        if f.get("model") or f.get("version"):
            up = f", up {fmt_age(f['uptime'])}" if f.get("uptime") else ""
            lines.append((f"{f.get('model', '')} {f.get('version', '')}{up}".strip(), C_GREY))
        for text, fg in lines:
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)
            y += 1


class VolumesWidget:
    """Volumes and storage pools, worst first. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith(("volume/", "pool/"))),
                     key=lambda i: (-int(i.severity), i.key))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no volumes" if view.items else "no data")
            return
        rows = []
        for i in its:
            used = i.labels.get("used_pct")
            rows.append((_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.labels.get("note") or i.detail, C_GREY),
                         f"{float(used):.0f}%" if used else ""))
        draw_table(canvas, (Column("SEV", 4, 10), Column("VOLUME", 8, 9), Column("STATE", 10, 5),
                            Column("USED", 4, 3, "r", 5)), rows)


class DisksWidget:
    """Disks, worst first, with model, SMART state and temperature. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith("disk/")), key=lambda i: (-int(i.severity), i.key))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no disks" if view.items else "no data")
            return
        rows = []
        for i in its:
            t = i.labels.get("temp")
            rows.append((_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.labels.get("model", ""), C_GREY),
                         Cell(i.detail, C_GREY), f"{t} C" if t else ""))
        draw_table(canvas, (Column("SEV", 4, 10), Column("DISK", 6, 9), Column("MODEL", 8, 2),
                            Column("STATE", 8, 5), Column("TEMP", 4, 3, "r", 6)), rows)


SynologyPlugin.widgets = {"health": HealthWidget, "volumes": VolumesWidget, "disks": DisksWidget,
                          "problems": ProblemsWidget}

HealthWidget.size_hints = SizeHints((28, 6), (50, 9), (100, 16), "both")
VolumesWidget.size_hints = SizeHints((32, 6), (60, 10), None, "both")
DisksWidget.size_hints = SizeHints((32, 8), (70, 16), None, "both")
