"""frigate plugin: camera and detector health from a Frigate NVR (docs/plugins/frigate.md).

Read-only: only ``GET /api/stats``, ``/api/config`` and ``/api/version`` (also used by Test). It never asks for
events, snapshots, thumbnails, clips or any picture.
"""

from __future__ import annotations

import json
import time
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, notice, read_since, write_since)

SEVERITY_DEFAULTS = {"camera_offline": "crit", "detector_slow": "warn", "storage": "warn", "storage_full": "crit"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_BYTES = 2_000_000


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class FrigatePlugin(Plugin):
    api = 1
    name = "frigate"
    title = "Frigate"
    category = "cameras"
    summary = "Camera and detector health from Frigate (no images)."
    keywords = ('nvr', 'camera', 'detector', 'coral', 'recordings', 'storage')
    default_interval = 30.0
    secrets = {"token": "Token for the authentication header, only when Frigate or a proxy in front of it asks for one "
                        "(empty on the unauthenticated port)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Frigate URL",
                    "description": "Base URL of Frigate, e.g. http://node1.example.net:5000 (the plugin adds /api/...)",
                    "x-ttywall": {"order": 1}},
            "auth_header": {"type": "string", "default": "Authorization", "title": "Authentication header",
                            "description": "Header that carries the token; Authorization sends it as Bearer",
                            "x-ttywall": {"order": 2, "advanced": True}},
            "offline_after": {"type": "number", "minimum": 0, "maximum": 86400, "default": 120,
                              "title": "Camera offline after (s)",
                              "description": "A camera delivering 0 fps for this long is a problem",
                              "x-ttywall": {"order": 3}},
            "inference_warn": {"type": "number", "minimum": 0, "maximum": 10000, "default": 100,
                               "title": "Slow detector (ms)",
                               "description": "A detector whose inference takes this long or longer is a warning; 0 switches it off",
                               "x-ttywall": {"order": 4}},
            "warn_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 90, "title": "Storage warning (%)",
                           "description": "A storage path this full is a warning; 0 switches it off",
                           "x-ttywall": {"order": 5}},
            "crit_usage": {"type": "number", "minimum": 0, "maximum": 100, "default": 98, "title": "Storage critical (%)",
                           "description": "A storage path this full is critical; 0 switches it off",
                           "x-ttywall": {"order": 6, "advanced": True}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored cameras",
                       "description": "One per line: a camera name that is never a problem",
                       "x-ttywall": {"order": 7, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "camera_offline: no frames; detector_slow: inference too slow; storage: over the "
                                        "warning level; storage_full: over the critical level",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        self._down: dict[str, tuple[Severity, float]] = {}
        self._saved: dict[str, Any] = {}
        self._loaded = False

    def _now(self) -> float:
        return time.time()

    async def _get(self, ctx: Context, path: str, *, text: bool = False, optional: bool = False) -> Any:
        headers = {"Accept": "application/json"}
        token = ctx.secret("token")
        if token:
            hdr = str(ctx.config.get("auth_header") or "Authorization").strip()
            if "\r" in hdr or "\n" in hdr or ":" in hdr or not hdr:
                raise ValueError("the authentication header name is not valid")
            headers[hdr] = f"Bearer {token}" if hdr.lower() == "authorization" else token
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", headers=headers) as r:
            if optional and r.status == 403:
                return None  # a viewer that may read the stats but not this: the stats still count
            if r.status in (401, 403):
                raise AuthError(f"Frigate rejected the request (HTTP {r.status}); check the token and header")
            if r.status != 200:
                if optional:
                    return None
                raise ConnectionError(f"Frigate answered HTTP {r.status} for {path}")
            raw = await r.content.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError(f"Frigate's answer for {path} is too large")
        if text:
            return raw.decode("utf-8", "replace").strip()
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError("Frigate answered non-JSON") from None

    async def poll(self, ctx: Context) -> Snapshot:
        stats = await self._get(ctx, "/api/stats")
        if not isinstance(stats, dict) or not isinstance(stats.get("cameras"), dict):
            raise ValueError("unexpected answer from Frigate")
        enabled: dict[str, bool] = {}
        try:
            cfg = await self._get(ctx, "/api/config", optional=True)
            cams = cfg.get("cameras") if isinstance(cfg, dict) else None
            if isinstance(cams, dict):
                enabled = {str(k): v.get("enabled", True) is not False for k, v in cams.items() if isinstance(v, dict)}
        except (ValueError, ConnectionError, OSError):
            pass  # the configuration only tells which cameras are switched off
        version = None
        try:
            version = await self._get(ctx, "/api/version", text=True, optional=True)
        except (ValueError, ConnectionError, OSError):
            pass
        try:
            return self._build(ctx, stats, enabled, version)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Frigate ({type(e).__name__})") from None

    def _build(self, ctx: Context, stats: Mapping[str, Any], enabled: Mapping[str, bool],
               version: str | None) -> Snapshot:
        config = ctx.config
        if not self._loaded:
            self._down, self._saved, self._loaded = read_since(ctx), {}, True
        now = self._now()
        sev = {**SEVERITY_DEFAULTS, **(config.get("severity") or {})}
        offline_after = _num(config.get("offline_after", 120)) or 0
        slow = _num(config.get("inference_warn", 100)) or 0
        warn_use = _num(config.get("warn_usage", 90)) or 0
        crit_use = _num(config.get("crit_usage", 98)) or 0
        ignore = {str(n).strip().lower() for n in (config.get("ignore") or [])} - {""}
        items: list[Item] = []
        cameras: list[dict[str, Any]] = []
        seen: set[str] = set()
        for name, c in stats["cameras"].items():
            if not isinstance(c, dict):
                raise ValueError("camera object expected")
            name = str(name)[:40]
            if name.lower() in ignore or enabled.get(name) is False:
                continue
            fps = _num(c.get("camera_fps"))
            if fps is None:
                raise ValueError("camera_fps expected")
            key = f"camera/{name}"
            seen.add(key)
            if fps <= 0:
                since = self._down.get(key, (Severity.CRIT, now))[1]
                self._down[key] = (Severity.CRIT, since)
                gone = max(0.0, now - since)
                if offline_after and gone >= offline_after:
                    s, detail = Severity.parse(sev["camera_offline"]), f"no frames for {int(gone // 60)} min"
                else:
                    s, detail = Severity.OK, "no frames yet"
            else:
                self._down.pop(key, None)
                s, detail = Severity.OK, f"{fps:g} fps"
            items.append(Item(key, name, s, detail, labels={"kind": "camera", "camera": name}))
            cameras.append({"name": name, "fps": fps, "process_fps": _num(c.get("process_fps")),
                            "detection_fps": _num(c.get("detection_fps")), "skipped_fps": _num(c.get("skipped_fps")),
                            "severity": s.name.lower()})
        for k in [k for k in self._down if k.startswith("camera/") and k not in seen]:
            del self._down[k]
        detectors: list[dict[str, Any]] = []
        for name, d in (stats.get("detectors") or {}).items():
            if not isinstance(d, dict):
                raise ValueError("detector object expected")
            name = str(name)[:40]
            ms = _num(d.get("inference_speed"))
            s = Severity.parse(sev["detector_slow"]) if ms is not None and slow and ms >= slow else Severity.OK
            items.append(Item(f"detector/{name}", name, s, f"{ms:.1f} ms" if ms is not None else "no data",
                              labels={"kind": "detector", "detector": name}))
            detectors.append({"name": name, "ms": ms, "severity": s.name.lower()})
        service = stats.get("service") if isinstance(stats.get("service"), dict) else {}
        storage: list[dict[str, Any]] = []
        for path, st in (service.get("storage") or {}).items():
            if not isinstance(st, dict):
                continue
            total, used = _num(st.get("total")), _num(st.get("used"))
            if not total or used is None:
                continue
            pct = max(0.0, min(100.0, used / total * 100))
            s = (Severity.parse(sev["storage_full"]) if crit_use and pct >= crit_use
                 else Severity.parse(sev["storage"]) if warn_use and pct >= warn_use else Severity.OK)
            path = str(path)[:60]
            items.append(Item(f"storage/{path}", path, s, f"{pct:.0f}% used",
                              labels={"kind": "storage", "path": path}))
            storage.append({"path": path, "total_mb": total, "used_mb": used, "pct": pct, "severity": s.name.lower()})
        ver = (version or str(service.get("version") or "")).strip()[:40] or None
        write_since(ctx, self._down, self._saved)
        bad = [i for i in items if i.severity >= Severity.WARN]
        fps_all = [c["fps"] for c in cameras]
        facts = {"cameras": cameras, "detectors": detectors, "storage": storage, "version": ver,
                 "camera_count": len(cameras), "cameras_offline": sum(1 for c in cameras if c["fps"] <= 0),
                 "detector_count": len(detectors), "problem_count": len(bad),
                 "inference_max": max((d["ms"] for d in detectors if d["ms"] is not None), default=None),
                 "storage_max_pct": max((s["pct"] for s in storage), default=None),
                 "fps_total": sum(fps_all) if fps_all else None,
                 "uptime": _num(service.get("uptime"))}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        stats = await self._get(ctx, "/api/stats")
        if not isinstance(stats, dict) or not isinstance(stats.get("cameras"), dict):
            raise ValueError("unexpected answer from Frigate")
        n, d = len(stats["cameras"]), len(stats.get("detectors") or {})
        return f"connected; {n} camera{'s' if n != 1 else ''}, {d} detector{'s' if d != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------

_RANK = {"crit": 0, "warn": 1, "info": 2, "ok": 3}


class CamerasWidget:
    """One row per camera, worst first: state, name, frames per second, detection fps. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        cams = view.facts.get("cameras")
        if not cams:
            notice(canvas, view, "no cameras" if view.items or view.facts else "no data")
            return
        cams = sorted(cams, key=lambda c: (_RANK.get(c["severity"], 3), c["name"]))
        if self.max:
            cams = cams[: self.max]
        rows = []
        for c in cams:
            s = c["severity"]
            down = c["fps"] <= 0
            word, fg = ("DOWN", C_RED) if s == "crit" else ("WARN", C_YELLOW) if s == "warn" else \
                ("idle", C_GREY) if down else ("ok", C_GREEN)
            det = c.get("detection_fps")
            rows.append((Cell(word, fg, s != "ok"), Cell(c["name"], C_WHITE), Cell(f"{c['fps']:g}", C_DIM),
                         Cell(f"{det:g}" if det is not None else "-", C_DIM)))
        draw_table(canvas, (Column("", 4, 10), Column("CAMERA", 6, 9, max_width=28), Column("FPS", 3, 8, "r"),
                            Column("DETECT", 6, 4, "r")), rows)


class DetectorsWidget:
    """One row per detector (inference time), then the storage paths with their fill. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        dets, sto = view.facts.get("detectors") or [], view.facts.get("storage") or []
        if not dets and not sto:
            notice(canvas, view, "no detectors" if view.items or view.facts else "no data")
            return
        rows = []
        for d in sorted(dets, key=lambda d: (_RANK.get(d["severity"], 3), d["name"])):
            warn = d["severity"] in ("warn", "crit")
            rows.append((Cell("SLOW" if warn else "ok", C_YELLOW if warn else C_GREEN, warn),
                         Cell(d["name"], C_WHITE), Cell(f"{d['ms']:.1f} ms" if d["ms"] is not None else "-", C_DIM)))
        for s in sorted(sto, key=lambda s: (_RANK.get(s["severity"], 3), s["path"])):
            bad = s["severity"] in ("warn", "crit")
            fg = C_RED if s["severity"] == "crit" else C_YELLOW
            rows.append((Cell("FULL" if bad else "ok", fg if bad else C_GREEN, bad),
                         Cell(s["path"], C_WHITE), Cell(f"{s['pct']:.0f}%", fg if bad else C_DIM)))
        if self.max:
            rows = rows[: self.max]
        draw_table(canvas, (Column("", 4, 10), Column("DETECTOR / STORAGE", 8, 9, max_width=40),
                            Column("VALUE", 5, 8, "r")), rows)


FrigatePlugin.widgets = {"cameras": CamerasWidget, "detectors": DetectorsWidget, "problems": ProblemsWidget}

CamerasWidget.size_hints = SizeHints((32, 6), (80, 12), None, "both")
DetectorsWidget.size_hints = SizeHints((32, 6), (80, 10), None, "both")
