"""scrutiny plugin: disk health (SMART) from a Scrutiny web app (docs/plugins/scrutiny.md).

Read-only: only ``GET /api/summary`` (also used by Test).
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, notice)

SEVERITY_DEFAULTS = {"failed": "crit", "warning": "warn", "temperature": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]


def _norm(v: Any) -> str:
    return str(v).strip().lower().removeprefix("/dev/")


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class ScrutinyPlugin(Plugin):
    api = 1
    name = "scrutiny"
    title = "Scrutiny"
    category = "storage"
    summary = "Disk health (SMART) from Scrutiny."
    keywords = ('smart', 'disk', 'hdd', 'ssd', 'nvme', 'temperature')
    default_interval = 900.0
    secrets = {"token": "Bearer token, only when a proxy in front of Scrutiny requires one (empty on a plain LAN install)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Scrutiny URL",
                    "description": "Base URL of the Scrutiny web app, e.g. http://node1.example.net:8080 "
                                   "(the plugin adds /api/summary)",
                    "x-ttywall": {"order": 1}},
            "temp_warn": {"type": "number", "minimum": 0, "maximum": 150, "default": 55,
                          "title": "Temperature warning (C)",
                          "description": "A disk at or above this temperature is a warning; 0 switches it off",
                          "x-ttywall": {"order": 2}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored disks",
                       "description": "One per line: a WWN, device name (sda) or label that is never a problem",
                       "x-ttywall": {"order": 3, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "failed: SMART itself reports failure; warning: Scrutiny's own thresholds are "
                                        "crossed; temperature: over the limit above",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    async def _summary(self, ctx: Context) -> Mapping[str, Any]:
        headers = {"Accept": "application/json"}
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/api/summary", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Scrutiny rejected the request (HTTP {r.status}); check the bearer token")
            if r.status != 200:
                raise ConnectionError(f"Scrutiny answered HTTP {r.status} for /api/summary")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("Scrutiny answered non-JSON") from None
        try:
            summary = body["data"]["summary"]
        except (KeyError, TypeError):
            raise ValueError("unexpected answer from Scrutiny") from None
        if not isinstance(summary, dict):
            raise ValueError("unexpected answer from Scrutiny")
        return summary

    async def poll(self, ctx: Context) -> Snapshot:
        summary = await self._summary(ctx)
        try:
            return self._build(summary, ctx.config)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Scrutiny ({type(e).__name__})") from None

    def _build(self, summary: Mapping[str, Any], config: Mapping[str, Any]) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(config.get("severity") or {})}
        limit = _num(config.get("temp_warn", 55)) or 0
        ignore = {_norm(n) for n in (config.get("ignore") or [])} - {""}
        items: list[Item] = []
        disks: list[dict[str, Any]] = []
        for wwn, entry in summary.items():
            dev = entry["device"]
            if not isinstance(dev, dict):
                raise ValueError("device object expected")
            if dev.get("archived") is True:  # archived in Scrutiny: hidden from its dashboard too
                continue
            smart = entry.get("smart") if isinstance(entry.get("smart"), dict) else {}
            name = str(dev.get("device_name") or wwn)[:30]
            label = str(dev.get("label") or "")[:40]
            if {_norm(wwn), _norm(name), _norm(label)} & ignore:
                continue
            model = str(dev.get("model_name") or "")[:40]
            host = str(dev.get("host_id") or "")[:40]
            status = int(dev.get("device_status") or 0)
            temp = _num(smart.get("temp"))
            hours = _num(smart.get("power_on_hours"))
            sevs: list[tuple[Severity, str]] = []
            if status & 1:
                sevs.append((Severity.parse(sev["failed"]), "SMART failed"))
            if status & 2:
                sevs.append((Severity.parse(sev["warning"]), "SMART warning"))
            hot = temp is not None and bool(limit) and temp >= limit
            if hot:
                sevs.append((Severity.parse(sev["temperature"]), f"{temp:.0f} C"))
            worst = max((s for s, _ in sevs), default=Severity.OK)
            reasons = [t for s, t in sevs if s == worst] if worst != Severity.OK else []
            detail = ", ".join(reasons) or (f"{temp:.0f} C" if temp is not None else "passed")
            title = " ".join(p for p in (f"{host}:" if host else "", f"/dev/{name.removeprefix('/dev/')}", model) if p)
            items.append(Item(f"disk/{wwn}", title[:80], worst, detail, upstream_ack=dev.get("muted") is True,
                              labels={"host": host, "device": name, "kind": "disk", "protocol": str(dev.get("device_protocol") or "")}))
            disks.append({"wwn": str(wwn), "host": host, "device": name, "model": model, "label": label, "temp": temp,
                          "hours": hours, "status": status, "hot": hot,
                          "protocol": str(dev.get("device_protocol") or ""),
                          "capacity": _num(dev.get("capacity")), "severity": worst.name.lower()})
        temps = [d["temp"] for d in disks if d["temp"] is not None]
        bad = [i for i in items if i.severity >= Severity.WARN]
        facts = {"disks": disks, "disk_count": len(disks), "failed": sum(1 for d in disks if d["status"] & 1),
                 "warning": sum(1 for d in disks if d["status"] & 2), "problem_count": len(bad),
                 "temp_max": max(temps) if temps else None}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = len(await self._summary(ctx))
        return f"connected; {n} disk{'s' if n != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------

_RANK = {"crit": 0, "warn": 1, "info": 2, "ok": 3}


def _size(b: float | None) -> str:
    if not b:
        return "-"
    for unit, d in (("T", 1e12), ("G", 1e9)):
        if b >= d:
            return f"{b / d:.3g}{unit}"
    return f"{b / 1e6:.0f}M"


def _age(hours: float | None) -> str:
    if hours is None:
        return "-"
    days = hours / 24
    return f"{days:.0f}d" if days < 365 else f"{days / 365:.1f}y"


class DisksWidget:
    """One row per disk, worst first: state, device, model, temperature, power-on time, size. Option ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        disks = view.facts.get("disks")
        if not disks:
            notice(canvas, view, "no disks" if view.items or view.facts else "no data")
            return
        disks = sorted(disks, key=lambda d: (_RANK.get(d["severity"], 3), d["host"], d["device"]))
        if self.max:
            disks = disks[: self.max]
        rows = []
        for d in disks:
            s = d["severity"]
            word, fg = ("FAIL", C_RED) if s == "crit" else ("WARN", C_YELLOW) if s == "warn" else ("ok", C_GREEN)
            t = d["temp"]
            hot = bool(d.get("hot"))
            rows.append((Cell(word, fg, s != "ok"),
                         Cell((d["host"] + ":" if d["host"] else "") + d["device"], C_WHITE),
                         Cell(d["model"], C_GREY),
                         Cell(f"{t:.0f}C" if t is not None else "-", C_YELLOW if hot else C_DIM),
                         Cell(_age(d["hours"]), C_DIM),
                         Cell(_size(d["capacity"]), C_DIM)))
        draw_table(canvas, (Column("", 4, 10), Column("DISK", 6, 9, max_width=28), Column("MODEL", 12, 3),
                            Column("TEMP", 4, 8, "r"), Column("AGE", 4, 5, "r"), Column("SIZE", 4, 4, "r")), rows)


ScrutinyPlugin.widgets = {"disks": DisksWidget, "problems": ProblemsWidget}

DisksWidget.size_hints = SizeHints((32, 6), (80, 12), None, "both")
