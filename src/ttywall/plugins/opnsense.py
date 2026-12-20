"""opnsense plugin: gateways, firmware updates and optionally interfaces and services over the OPNsense API
(docs/plugins/opnsense.md).

Read-only: only ``GET`` of an allow-list of read endpoints (``/api/routes/gateway/status``,
``/api/core/firmware/status``, ``/api/interfaces/overview/interfacesInfo``, ``/api/core/service/search``).
"""

from __future__ import annotations

import base64
import fnmatch
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, Cell, ProblemsWidget,
                                     draw_table, notice)

# the only paths this plugin ever requests
READ_ENDPOINTS = ("/api/routes/gateway/status", "/api/core/firmware/status", "/api/interfaces/overview/interfacesInfo",
                  "/api/core/service/search")

SEVERITY_DEFAULTS = {"gateway_down": "crit", "gateway_degraded": "warn", "firmware_update": "info",
                     "firmware_error": "warn", "reboot_required": "info", "interface_down": "warn",
                     "service_stopped": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
_NUM = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")
_DOWN = {"down", "force_down"}


def _num(v: Any) -> float | None:
    """'0.5 %', '12.3 ms', 4 -> number; '~', '', None -> None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM.match(str(v))
    return float(m.group(1)) if m else None


def _flag(v: Any) -> bool:
    return v is True or str(v).lower() in ("1", "true", "yes")


def _rows(body: Any, key: str, what: str) -> list[Mapping[str, Any]]:
    rows = body.get(key) if isinstance(body, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{what}: list of objects expected")
    return rows


class OpnsensePlugin(Plugin):
    api = 1
    name = "opnsense"
    title = "OPNsense"
    category = "network"
    summary = "OPNsense gateways (status, latency, loss), firmware updates, optionally interfaces and services."
    keywords = ("firewall", "router", "gateway", "wan", "firmware", "pfsense")
    default_interval = 30.0
    secrets = {"api_key": "API key of a read-only OPNsense user", "api_secret": "API secret belonging to the key"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Firewall URL",
                    "description": "Base URL of the OPNsense web interface, e.g. https://fw1.example.net",
                    "x-ttywall": {"order": 1}},
            "gateways": {"type": "array", "items": {"type": "string"}, "title": "Watched gateways",
                         "description": "One per line, names or patterns (WAN_*). Empty means all gateways",
                         "x-ttywall": {"order": 2}},
            "firmware": {"type": "boolean", "default": True, "title": "Firmware updates",
                         "description": "Report available updates, upgrades and a pending reboot",
                         "x-ttywall": {"order": 3}},
            "interfaces": {"type": "array", "items": {"type": "string"}, "title": "Watched interfaces",
                           "description": "One per line, names or patterns (wan, lan, opt*). Empty means none: "
                                          "interfaces are not asked for",
                           "x-ttywall": {"order": 4}},
            "services": {"type": "array", "items": {"type": "string"}, "title": "Watched services",
                         "description": "One per line, service names or patterns (unbound, dhcpd, openvpn*). Empty "
                                        "means none: services are not asked for",
                         "x-ttywall": {"order": 5}},
            "loss_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 10, "title": "Packet loss warning at",
                          "x-ttywall": {"order": 6, "unit": "%", "advanced": True}},
            "delay_warn": {"type": "number", "minimum": 0, "default": 200, "title": "Latency warning at",
                           "x-ttywall": {"order": 7, "unit": "ms", "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str) -> Any:
        assert path in READ_ENDPOINTS  # read-only by construction
        key = ctx.secret("api_key", required=True) or ""
        secret = ctx.secret("api_secret", required=True) or ""
        headers = {"Accept": "application/json",
                   "Authorization": "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()}
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(base + path, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"OPNsense rejected the API key (HTTP {r.status}); check the key, the secret and the "
                                "privileges of the user")
            if r.status != 200:
                raise ConnectionError(f"OPNsense answered HTTP {r.status} for {path}")
            try:
                return await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"OPNsense answered non-JSON for {path}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        gws = await self._get(ctx, "/api/routes/gateway/status")
        fw = await self._get(ctx, "/api/core/firmware/status") if cfg.get("firmware", True) else None
        ifs = (await self._get(ctx, "/api/interfaces/overview/interfacesInfo")) if cfg.get("interfaces") else None
        svc = (await self._get(ctx, "/api/core/service/search")) if cfg.get("services") else None
        try:
            return self._build(ctx, gws, fw, ifs, svc)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from OPNsense ({type(e).__name__})") from None

    def _build(self, ctx: Context, gws: Any, fw: Any, ifs: Any, svc: Any) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        loss_warn, delay_warn = float(cfg.get("loss_warn", 10)), float(cfg.get("delay_warn", 200))
        watch = [str(p) for p in (cfg.get("gateways") or [])]
        items: list[Item] = []
        facts: dict[str, Any] = {"kind": "opnsense"}

        up = down = degraded = 0
        for row in _rows(gws, "items", "gateway"):
            n = str(row["name"])
            if watch and not any(fnmatch.fnmatch(n, p) for p in watch):
                continue
            status = str(row.get("status") or "").lower()
            loss, delay = _num(row.get("loss")), _num(row.get("delay"))
            labels = {"kind": "gateway", "gateway": n, "address": str(row.get("address") or "")[:60]}
            if loss is not None:
                labels["loss"] = f"{loss:g}"
            if delay is not None:
                labels["delay_ms"] = f"{delay:g}"
            if status in _DOWN:
                down += 1
                s, detail = Severity.parse(sev["gateway_down"]), "down" if status == "down" else "forced down"
            elif status == "pending" or (not status and loss is None and delay is None):
                s, detail = Severity.OK, "pending"
            else:
                why = []
                # OPNsense's own per-gateway thresholds show as status loss / delay / delay+loss (dpinger)
                own_loss, own_delay = "loss" in status, "delay" in status
                if (loss is not None and loss >= loss_warn) or own_loss:
                    why.append(f"loss {loss:g}%" if loss is not None else "packet loss")
                if (delay is not None and delay >= delay_warn) or own_delay:
                    why.append(f"latency {delay:g} ms" if delay is not None else "high latency")
                if why:
                    degraded += 1
                    s, detail = Severity.parse(sev["gateway_degraded"]), ", ".join(why)
                else:
                    up += 1
                    s = Severity.OK
                    detail = "online"
            items.append(Item(f"gw/{n}", n, s, detail, labels=labels))
        facts.update(gw_up=up, gw_down=down, gw_degraded=degraded)

        facts.update(has_firmware=False)
        if fw is not None:
            if not isinstance(fw, dict):
                raise ValueError("firmware: object expected")
            fstatus = str(fw.get("status") or "").lower()
            n_up = len(fw.get("upgrade_packages") or [])
            n_new = len(fw.get("new_packages") or [])
            product = fw.get("product") if isinstance(fw.get("product"), dict) else {}
            version = str(product.get("product_version") or fw.get("product_version") or "")[:30]
            reboot = _flag(fw.get("needs_reboot"))
            facts.update(has_firmware=True, firmware_status=fstatus, version=version, needs_reboot=reboot,
                         updates=n_up + n_new)
            if fstatus in ("update", "upgrade"):
                what = "upgrade" if fstatus == "upgrade" else "update"
                detail = f"{what} available" + (f" ({n_up + n_new} package{'s' if n_up + n_new != 1 else ''})" if n_up + n_new else "")
                items.append(Item("firmware", "firmware", Severity.parse(sev["firmware_update"]), detail,
                                  labels={"kind": "firmware", "status": fstatus}))
            elif fstatus == "error":
                items.append(Item("firmware", "firmware", Severity.parse(sev["firmware_error"]),
                                  str(fw.get("status_msg") or "update check failed")[:60], labels={"kind": "firmware"}))
            else:
                items.append(Item("firmware", "firmware", Severity.OK, "up to date" + (f", {version}" if version else ""),
                                  labels={"kind": "firmware", "status": fstatus}))
            if reboot:
                items.append(Item("reboot", "reboot", Severity.parse(sev["reboot_required"]), "reboot required",
                                  labels={"kind": "firmware"}))

        iw = [str(p) for p in (cfg.get("interfaces") or [])]
        if ifs is not None:
            if_up = if_down = 0
            for row in _rows(ifs, "rows", "interface"):
                ident = str(row.get("identifier") or row.get("device") or row["description"])
                desc = str(row.get("description") or ident)
                if not any(fnmatch.fnmatch(x, p) for p in iw for x in (ident, desc, str(row.get("device") or ""))):
                    continue
                if row.get("enabled") in (False, 0, "0", "false"):
                    continue  # a disabled interface is down on purpose
                is_up = str(row.get("status") or "").lower() in ("up", "associated", "active")
                if is_up:
                    if_up += 1
                    items.append(Item(f"if/{ident}", desc, Severity.OK, "up", labels={"kind": "interface"}))
                else:
                    if_down += 1
                    items.append(Item(f"if/{ident}", desc, Severity.parse(sev["interface_down"]),
                                      str(row.get("status") or "down")[:30], labels={"kind": "interface"}))
            facts.update(if_up=if_up, if_down=if_down)

        sw = [str(p) for p in (cfg.get("services") or [])]
        if svc is not None:
            run = stopped = 0
            for row in _rows(svc, "rows", "service"):
                n = str(row["name"])
                if not any(fnmatch.fnmatch(n, p) for p in sw):
                    continue
                label = str(row.get("description") or n)[:40]
                if _flag(row.get("running")):
                    run += 1
                    items.append(Item(f"svc/{n}", label, Severity.OK, "running", labels={"kind": "service"}))
                else:
                    stopped += 1
                    items.append(Item(f"svc/{n}", label, Severity.parse(sev["service_stopped"]), "stopped",
                                      labels={"kind": "service"}))
            facts.update(svc_running=run, svc_stopped=stopped)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        body = await self._get(ctx, "/api/routes/gateway/status")
        n = len(_rows(body, "items", "gateway"))
        return f"connected; {n} gateway{'s' if n != 1 else ''}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _sev_cell(i: Item) -> Cell:
    return Cell(SEV_WORD.get(i.severity, "?"), SEV_FG.get(i.severity, C_GREY), i.severity >= Severity.WARN)


def _ms(v: str | None) -> str:
    return f"{float(v):.1f}" if v else ""


class GatewaysWidget:
    """Gateways, worst first, with latency and loss. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.key.startswith("gw/")), key=lambda i: (-int(i.severity), i.title))
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no gateways" if view.items else "no data")
            return
        rows = [(_sev_cell(i), Cell(i.title, C_WHITE), Cell(i.detail, C_GREY),
                 _ms(i.labels.get("delay_ms")), (i.labels["loss"] + "%") if "loss" in i.labels else "") for i in its]
        draw_table(canvas, (Column("SEV", 4, 10), Column("GATEWAY", 8, 9), Column("STATE", 8, 5),
                            Column("MS", 4, 3, "r", 5), Column("LOSS", 4, 3, "r", 5)), rows)


class StatusWidget:
    """Summary: gateways, firmware, interfaces, services and the version."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "gw_up" not in f:
            notice(canvas, view, "no data")
            return
        lines: list[tuple[str, int]] = []
        bad = f.get("gw_down", 0) + f.get("gw_degraded", 0)
        lines.append((f"gateways {f['gw_up']} online, {f.get('gw_down', 0)} down, {f.get('gw_degraded', 0)} degraded",
                      C_RED if f.get("gw_down") else (C_YELLOW if bad else C_GREEN)))
        if f.get("has_firmware"):
            st = f.get("firmware_status")
            if st in ("update", "upgrade"):
                lines.append((f"firmware {st} available ({f.get('updates', 0)})", C_YELLOW))
            elif st == "error":
                lines.append(("firmware check failed", C_YELLOW))
            else:
                lines.append(("firmware up to date", C_GREEN))
            if f.get("needs_reboot"):
                lines.append(("reboot required", C_YELLOW))
        if "if_up" in f:
            lines.append((f"interfaces {f['if_up']} up, {f['if_down']} down", C_RED if f["if_down"] else C_GREEN))
        if "svc_running" in f:
            lines.append((f"services {f['svc_running']} running, {f['svc_stopped']} stopped",
                          C_YELLOW if f["svc_stopped"] else C_GREEN))
        if f.get("version"):
            lines.append((f"OPNsense {f['version']}", C_GREY))
        for y, (text, fg) in enumerate(lines):
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)


OpnsensePlugin.widgets = {"gateways": GatewaysWidget, "status": StatusWidget, "problems": ProblemsWidget}

GatewaysWidget.size_hints = SizeHints((32, 6), (60, 10), None, "both")
StatusWidget.size_hints = SizeHints((28, 4), (50, 8), (100, 12), "both")
