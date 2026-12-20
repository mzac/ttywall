"""syncthing plugin: folders out of sync and devices not seen (docs/plugins/syncthing.md).

Read-only: only GET on ``/rest/config/folders``, ``/rest/config/devices``, ``/rest/db/status``,
``/rest/system/status``, ``/rest/system/connections`` and ``/rest/stats/device``. It never pauses, rescans,
overrides or reverts anything.
"""

from __future__ import annotations

import asyncio
import datetime
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView
from ttywall.plugin_api import SizeHints, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, fmt_num, notice)

MAX_FOLDERS = 200
MAX_DEVICES = 200
DB_PARALLEL = 4  # /rest/db/status is expensive for Syncthing: a few at a time


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0.0


def _text(v: Any, n: int = 60) -> str:
    """Text from Syncthing is untrusted: printable characters only, shortened."""
    return "".join(c for c in str(v) if c.isprintable())[:n]


def _epoch(text: Any) -> float | None:
    """An RFC 3339 time as epoch seconds; None for a missing value or Syncthing's "never" (year 1)."""
    try:
        t = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return t if t > 86400 else None


def _short(dev_id: str) -> str:
    return dev_id.split("-")[0][:7] or "?"


def fmt_bytes(n: float) -> str:
    for div, suf in ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + " " + suf
    return f"{n:.0f} B"


class SyncthingPlugin(Plugin):
    api = 1
    name = "syncthing"
    title = "Syncthing"
    category = "servers"
    summary = "Folders out of sync and devices not seen from Syncthing."
    keywords = ('sync', 'folders', 'devices', 'files')
    default_interval = 60.0
    secrets = {"api_key": "Syncthing API key (Actions, Settings, GUI, API Key)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Syncthing URL",
                    "description": "Address of the web interface, e.g. http://node1.example.net:8384 "
                                   "(the plugin adds /rest)",
                    "x-ttywall": {"order": 1}},
            "out_of_sync_minutes": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 60,
                                    "title": "Out of sync for (minutes)",
                                    "description": "A folder that still needs files after this long is a warning "
                                                   "(0: at once). Folder errors are a warning at once",
                                    "x-ttywall": {"order": 2}},
            "device_hours": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 24,
                             "title": "Device not seen for (hours)",
                             "description": "A device that is not connected and was last seen longer ago is a warning",
                             "x-ttywall": {"order": 3}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored folders and devices",
                       "description": "One per line, folder IDs or labels and device names or IDs that are never a problem",
                       "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._need_since: dict[str, float] = {}
        self._off_since: dict[str, float] = {}
        self._err_since: dict[str, float] = {}
        self._bytes: tuple[float, float, float] | None = None  # time, in, out
        self._dev_bytes: dict[str, tuple[float, float, float]] = {}  # device -> time, in, out
        self._loaded = False
        self._saved: dict[str, dict[str, float]] = {}

    @staticmethod
    def _clean_times(raw: Any, now: float) -> dict[str, float]:
        out: dict[str, float] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= now:
                    out[k] = float(v)
        return out

    def _load(self, ctx: Context, now: float) -> None:
        """Pick up the first-seen times a previous run saved (damaged values are ignored)."""
        self._loaded = True
        try:
            raw = ctx.load_state()
        except Exception:  # noqa: BLE001 - a state that cannot be read only restarts the clocks
            raw = None
        if isinstance(raw, dict):
            self._need_since = self._clean_times(raw.get("need_since"), now)
            self._off_since = self._clean_times(raw.get("off_since"), now)
            self._err_since = self._clean_times(raw.get("err_since"), now)
        self._saved = {"need_since": dict(self._need_since), "off_since": dict(self._off_since),
                       "err_since": dict(self._err_since)}

    def _save(self, ctx: Context) -> None:
        cur = {"need_since": dict(self._need_since), "off_since": dict(self._off_since),
               "err_since": dict(self._err_since)}
        if cur != self._saved:
            self._saved = cur
            ctx.save_state(cur)

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None) -> Any:
        key = ctx.secret("api_key", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params,
                                  headers={"X-API-Key": key, "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Syncthing rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Syncthing answered HTTP {r.status} for {path}")
            try:
                return await r.json(content_type=None)
            except ValueError:
                raise ValueError("Syncthing answered non-JSON") from None

    async def poll(self, ctx: Context) -> Snapshot:
        folders = await self._get(ctx, "/rest/config/folders")
        devices = await self._get(ctx, "/rest/config/devices")
        status = await self._get(ctx, "/rest/system/status")
        conns = await self._get(ctx, "/rest/system/connections")
        stats = await self._get(ctx, "/rest/stats/device")
        if not isinstance(folders, list) or not isinstance(devices, list) or not isinstance(status, dict) \
                or not isinstance(conns, dict) or not isinstance(stats, dict):
            raise ValueError("unexpected answer from Syncthing")
        folders = [f for f in folders if isinstance(f, dict) and f.get("id")][:MAX_FOLDERS]
        gate = asyncio.Semaphore(DB_PARALLEL)

        async def db_status(fid: str) -> Any:
            async with gate:
                return await self._get(ctx, "/rest/db/status", {"folder": fid})

        dbs = await asyncio.gather(*(db_status(str(f["id"])) for f in folders if not f.get("paused")))
        db_of = {str(f["id"]): d for f, d in zip((f for f in folders if not f.get("paused")), dbs)}
        try:
            return self._build(ctx, folders, devices[:MAX_DEVICES + 1], db_of, status, conns, stats)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Syncthing ({type(e).__name__})") from None

    def _build(self, ctx: Context, folders: list[Any], devices: list[Any], db_of: Mapping[str, Any],
               status: Mapping[str, Any], conns: Mapping[str, Any], stats: Mapping[str, Any]) -> Snapshot:
        now = self._now()
        if not self._loaded:
            self._load(ctx, now)
        grace = float(ctx.config.get("out_of_sync_minutes", 60)) * 60
        dev_grace = float(ctx.config.get("device_hours", 24)) * 3600
        ignore = {str(n).strip().lower() for n in (ctx.config.get("ignore") or []) if str(n).strip()}
        me = str(status.get("myID") or "")
        items: list[Item] = []
        frows: list[dict[str, Any]] = []
        seen_f: set[str] = set()
        for f in folders:
            fid = str(f["id"])
            label = _text(f.get("label") or fid)
            if fid.lower() in ignore or label.lower() in ignore:
                continue
            seen_f.add(fid)
            paused = bool(f.get("paused"))
            db = db_of.get(fid)
            if not isinstance(db, dict):
                db = {}
            state = "paused" if paused else _text(db.get("state") or "unknown", 20)
            need_b, need_f = _num(db.get("needBytes")), int(_num(db.get("needFiles")))
            errors = int(_num(db.get("errors")) + _num(db.get("pullErrors")))
            behind = not paused and (need_f > 0 or need_b > 0) and state != "unknown"
            since = None
            if behind:
                since = self._need_since.setdefault(fid, now)
            else:
                self._need_since.pop(fid, None)
            failing = not paused and (state == "error" or errors > 0)
            if failing:
                err_since = self._err_since.setdefault(fid, now)
            else:
                self._err_since.pop(fid, None)
            sev, detail = Severity.OK, "up to date"
            if paused:
                sev, detail = Severity.INFO, "paused"
            elif state == "error" or errors:
                sev, detail = Severity.WARN, f"{errors} error{'s' if errors != 1 else ''}" if errors else "folder error"
                since = min(since, err_since) if since else err_since
            elif behind:
                detail = f"needs {need_f} files, {fmt_bytes(need_b)}"
                if now - (since or now) >= grace:
                    sev = Severity.WARN
            elif state not in ("idle", "unknown"):
                detail = state
            items.append(Item(f"folder/{fid}", f"Folder {label}", sev, detail,
                              since=since if sev >= Severity.WARN else None,
                              labels={"kind": "folder", "folder": fid}))
            frows.append({"id": fid, "label": label, "state": state, "paused": paused, "need_bytes": need_b,
                          "need_files": need_f, "errors": errors, "global_bytes": _num(db.get("globalBytes")),
                          "global_files": int(_num(db.get("globalFiles"))),
                          "behind_since": self._need_since.get(fid), "severity": sev.name.lower()})
        for k in set(self._need_since) - seen_f:
            del self._need_since[k]
        for k in set(self._err_since) - seen_f:
            del self._err_since[k]

        cmap = conns.get("connections") if isinstance(conns.get("connections"), dict) else {}
        drows: list[dict[str, Any]] = []
        seen_d: set[str] = set()
        for d in devices:
            if not isinstance(d, dict) or not d.get("deviceID"):
                continue
            did = str(d["deviceID"])
            if did == me:
                continue
            name = _text(d.get("name") or _short(did))
            if did.lower() in ignore or name.lower() in ignore:
                continue
            seen_d.add(did)
            c = cmap.get(did) if isinstance(cmap.get(did), dict) else {}
            connected = bool(c.get("connected"))
            paused = bool(d.get("paused") or c.get("paused"))
            last = _epoch((stats.get(did) or {}).get("lastSeen")) if isinstance(stats.get(did), dict) else None
            if connected or paused:
                self._off_since.pop(did, None)
            else:  # never seen: counted from the first poll that found it away
                self._off_since.setdefault(did, now)
            ref = now if connected else (last or self._off_since.get(did))
            sev, detail = Severity.OK, "connected"
            if paused:
                sev, detail = Severity.INFO, "paused"
            elif not connected:
                away = now - ref if ref else 0.0
                detail = f"last seen {fmt_age(away)} ago" if last else f"not seen since ttywall started {fmt_age(away)} ago"
                if away >= dev_grace:
                    sev = Severity.WARN
                else:
                    detail = "offline, " + detail
            items.append(Item(f"device/{did}", f"Device {name}", sev, detail,
                              since=(ref if sev >= Severity.WARN else None),
                              labels={"kind": "device", "device": _short(did)}))
            d_in, d_out = _num(c.get("inBytesTotal")), _num(c.get("outBytesTotal"))
            prev = self._dev_bytes.get(did)
            r_in = r_out = 0.0
            if connected and prev and now > prev[0] and d_in >= prev[1] and d_out >= prev[2]:
                r_in, r_out = (d_in - prev[1]) / (now - prev[0]), (d_out - prev[2]) / (now - prev[0])
            if connected:
                self._dev_bytes[did] = (now, d_in, d_out)
            else:
                self._dev_bytes.pop(did, None)
            drows.append({"id": _short(did), "name": name, "connected": connected, "paused": paused,
                          "in_rate": r_in, "out_rate": r_out,
                          "last_seen": last, "address": _text(c.get("address"), 40) if connected else "", "severity": sev.name.lower()})
        for k in set(self._off_since) - seen_d:
            del self._off_since[k]
        for k in set(self._dev_bytes) - seen_d:
            del self._dev_bytes[k]
        self._save(ctx)

        total = conns.get("total") if isinstance(conns.get("total"), dict) else {}
        t_in, t_out = _num(total.get("inBytesTotal")), _num(total.get("outBytesTotal"))
        in_rate = out_rate = 0.0
        if self._bytes and now > self._bytes[0] and t_in >= self._bytes[1] and t_out >= self._bytes[2]:
            dt = now - self._bytes[0]
            in_rate, out_rate = (t_in - self._bytes[1]) / dt, (t_out - self._bytes[2]) / dt
        self._bytes = (now, t_in, t_out)
        facts = {"folders": frows, "devices": drows, "folder_count": len(frows), "device_count": len(drows),
                 "folders_out_of_sync": sum(1 for r in frows if r["severity"] == "warn"),
                 "devices_away": sum(1 for r in drows if r["severity"] == "warn"),
                 "need_bytes": sum(r["need_bytes"] for r in frows), "need_files": sum(r["need_files"] for r in frows),
                 "in_rate": in_rate, "out_rate": out_rate, "uptime": _num(status.get("uptime"))}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        st = await self._get(ctx, "/rest/system/status")
        if not isinstance(st, dict):
            raise ValueError("unexpected answer from Syncthing")
        n = await self._get(ctx, "/rest/config/folders")
        count = len(n) if isinstance(n, list) else 0
        return f"connected; {count} folder{'s' if count != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------

_SEV_FG = {"ok": C_GREEN, "info": C_DIM, "warn": C_YELLOW}


class FoldersWidget:
    """One row per folder: state, what is still needed. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = view.facts.get("folders")
        if rows_in is None:
            notice(canvas, view, "no data")
            return
        if not rows_in:
            notice(canvas, view, "no folders")
            return
        order = sorted(rows_in, key=lambda r: (r["severity"] != "warn", r["label"].lower()))
        if self.max:
            order = order[: self.max]
        rows = []
        for r in order:
            fg = _SEV_FG.get(r["severity"], C_GREY)
            need = "-" if r["paused"] else "up to date" if not (r["need_files"] or r["need_bytes"]) else f"{r['need_files']} files, {fmt_bytes(r['need_bytes'])}"
            if r["errors"]:
                need = f"{r['errors']} error{'s' if r['errors'] != 1 else ''}"
            rows.append((Cell(r["label"], C_WHITE), Cell(r["state"], fg, r["severity"] == "warn"), Cell(need, C_GREY)))
        draw_table(canvas, (Column("FOLDER", 6, 9, max_width=30), Column("STATE", 5, 8), Column("NEEDS", 8, 3)), rows)


class DevicesWidget:
    """One row per remote device: connected or when it was last seen, with the transfer rate in the last line."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = view.facts.get("devices")
        if rows_in is None:
            notice(canvas, view, "no data")
            return
        if not rows_in:
            notice(canvas, view, "no remote devices")
            return
        order = sorted(rows_in, key=lambda r: (r["severity"] != "warn", r["name"].lower()))
        if self.max:
            order = order[: self.max]
        rows = []
        for r in order:
            fg = _SEV_FG.get(r["severity"], C_GREY)
            if r["connected"]:
                seen = "now"
            elif r["last_seen"]:
                seen = fmt_age(view.now - r["last_seen"])
            else:
                seen = "never"
            word = "paused" if r["paused"] else ("online" if r["connected"] else "away")
            rate = f"{fmt_bytes(r.get('in_rate', 0))}/s {fmt_bytes(r.get('out_rate', 0))}/s" \
                if r["connected"] and (r.get("in_rate") or r.get("out_rate")) else "-"
            rows.append((Cell(r["name"], C_WHITE), Cell(word, fg, r["severity"] == "warn"), Cell(seen, C_GREY),
                         Cell(rate, C_DIM)))
        used = draw_table(canvas, (Column("DEVICE", 6, 9, max_width=30), Column("STATE", 5, 8), Column("SEEN", 4, 3, "r"),
                                   Column("IN/OUT", 12, 1, "r")), rows)
        f = view.facts
        if used < canvas.h and (f.get("in_rate") or f.get("out_rate")):
            canvas.text_ellipsis(0, canvas.h - 1, f"in {fmt_bytes(f['in_rate'])}/s  out {fmt_bytes(f['out_rate'])}/s",
                                 canvas.w, C_DIM)


SyncthingPlugin.widgets = {"folders": FoldersWidget, "devices": DevicesWidget, "problems": ProblemsWidget}

FoldersWidget.size_hints = SizeHints((32, 6), (60, 12), (100, 30), "both")
DevicesWidget.size_hints = SizeHints((32, 6), (50, 10), (100, 30), "both")
