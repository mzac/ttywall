"""spatiumddi plugin: SpatiumDDI, DNS, DHCP and IP address management (docs/plugins/spatiumddi.md). Read-only: a
closed allow-list of ``GET`` requests under ``/api/v1``, with an API token that has the ``read`` scope only.

``/api/v1/summary`` is the base of every poll; the other paths are asked only for what is switched on and only for a
section the summary does not withhold."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Series, Severity, SizeHints, Snapshot
from ttywall.plugin_api import SourceView, TermProfile, Column
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, Cell,
                                     MeterCell, ProblemsWidget, Tile, draw_table, draw_tiles, fmt_age, fmt_num,
                                     notice, parse_iso, read_capped, spark)

MAX_BODY = 16 * 1024 * 1024
MAX_GROUPS = 50
MAX_SERVERS = 200
MAX_LISTED = 100  # subnets and alerts published
ALERT_PAGE = 500
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# the closed allow-list: every request is a GET to one of these paths (relative to <url>/api/v1)
ALLOWED = (
    re.compile(r"^/summary\Z"),
    re.compile(r"^/alerts/events\Z"),
    re.compile(rf"^/dns/groups/{UUID}/servers\Z"),
    re.compile(r"^/dhcp/servers\Z"),
    re.compile(r"^/ipam/subnets\Z"),
    re.compile(r"^/metrics/(dns|dhcp)/timeseries\Z"),
)
SECTIONS = ("ipam", "new_devices", "dns", "dhcp", "alerts")
CONFIG_FAILING = {"reverted", "revert_failed", "no_previous"}
HA_TROUBLE = {"communications-interrupted", "partner-down", "terminated"}
# subjects of an alert whose text is kept when subnets are hidden (any address in it is still removed)
SAFE_SUBJECTS = {"server", "dns_server", "dhcp_server", "dns_server_group", "dhcp_server_group", "appliance",
                 "platform"}
ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?!\w|\.\d)"
                     r"|(?<![\w:])(?=[0-9a-fA-F:]*:[0-9a-fA-F]*:)[0-9a-fA-F:]{3,45}(?:/\d{1,3})?(?![\w:])")
SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"server_down": "crit", "server_error": "warn", "config_failing": "warn", "ha_degraded": "warn",
                     "usage_warning": "warn", "usage_critical": "crit", "alert_critical": "crit",
                     "alert_warning": "warn", "alert_info": "info", "platform_degraded": "warn"}
WITHHELD_WORD = {"permission": "not permitted", "token_scoped": "not permitted", "module_disabled": "switched off"}


def _text(v: Any, limit: int = 80) -> str:
    return " ".join(str(v or "").split())[:limit]


def _int(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("a number is missing")
    return int(v)


def _rate(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _rows(v: Any) -> list[dict[str, Any]]:
    if not isinstance(v, list):
        raise ValueError("a list is missing")
    return [x for x in v if isinstance(x, dict)]


def _id(v: Any) -> str:
    s = str(v or "")
    if not re.fullmatch(UUID, s):
        raise ValueError("an id is not a UUID")
    return s.lower()


class SpatiumDdiPlugin(Plugin):
    api = 1
    name = "spatiumddi"
    title = "SpatiumDDI"
    category = "dns"
    summary = "DNS and DHCP servers, pool and subnet usage and open alerts from SpatiumDDI."
    keywords = ("ddi", "dns", "dhcp", "ipam", "subnet", "address", "lease", "kea", "bind")
    default_interval = 60.0
    secrets = {"token": "API token (sddi_...) with the read scope only"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "SpatiumDDI URL",
                    "description": "e.g. https://ddi.example.com (the plugin adds /api/v1)", "x-ttywall": {"order": 1}},
            "servers": {"type": "boolean", "default": True, "title": "Check every server",
                        "description": "One item per DNS and DHCP server; off: only the group counts of the summary",
                        "x-ttywall": {"order": 2}},
            "subnets": {"type": "boolean", "default": True, "title": "Check every subnet",
                        "description": "Off: only the subnets tagged ha:track in SpatiumDDI",
                        "x-ttywall": {"order": 3}},
            "alerts": {"type": "boolean", "default": True, "title": "All open alerts",
                       "description": "Off: only the ten newest, which the summary already carries",
                       "x-ttywall": {"order": 4}},
            "graphs": {"type": "boolean", "default": False, "title": "Traffic history",
                       "description": "DNS queries and DHCP acknowledgements of the last 24 hours",
                       "x-ttywall": {"order": 5}},
            "warn_usage": {"type": "number", "minimum": 1, "maximum": 100, "default": 80,
                           "title": "Pool and subnet warning at (%)", "x-ttywall": {"order": 6}},
            "crit_usage": {"type": "number", "minimum": 1, "maximum": 100, "default": 95,
                           "title": "Pool and subnet critical at (%)", "x-ttywall": {"order": 7}},
            "hide_subnets": {"type": "boolean", "default": False, "title": "Hide subnet names and addresses",
                             "description": "Subnets and pools are shown by a short id; alert texts about them are "
                                            "left out and addresses are removed from the others",
                             "x-ttywall": {"order": 8}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        w, c = options.get("warn_usage", 80), options.get("crit_usage", 95)
        if isinstance(w, (int, float)) and isinstance(c, (int, float)) and w > c:
            return ["warn_usage"], "the warning level must not be above the critical level"
        return None

    # ---- requests -----------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, path: str, params: Mapping[str, str] | None = None,
                   part: bool = False) -> tuple[Any, str]:
        """``(answer, "")`` of one GET. With ``part`` (not the summary) a 403 or 404 is ``(None, reason)``: that
        part is not permitted or switched off, the rest of the source still works."""
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        async with ctx.http().get(f"{base}/api/v1{path}", params=params, headers=headers,
                                  allow_redirects=False) as r:
            if part and r.status in (403, 404):
                return None, "permission" if r.status == 403 else "module_disabled"
            if r.status in (401, 403):
                raise AuthError(f"SpatiumDDI rejected the API token (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"SpatiumDDI answered HTTP {r.status} for /api/v1{path}")
            raw = await read_capped(r, MAX_BODY, "the SpatiumDDI answer")
        try:
            return json.loads(raw), ""
        except ValueError:
            raise ValueError("SpatiumDDI answered non-JSON") from None

    async def _summary(self, ctx: Context) -> dict[str, Any]:
        body, _ = await self._get(ctx, "/summary")
        if not isinstance(body, dict) or not isinstance(body.get("platform"), dict) \
                or not isinstance(body.get("withheld"), dict) or any(k not in body for k in SECTIONS):
            raise ValueError("unexpected answer from SpatiumDDI for /api/v1/summary")
        return body

    # ---- poll ---------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        doc = await self._summary(ctx)
        cfg = ctx.config
        sev = {k: Severity.parse(v) for k, v in {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}.items()}
        hide = bool(cfg.get("hide_subnets", False))
        warn, crit = float(cfg.get("warn_usage", 80)), float(cfg.get("crit_usage", 95))
        withheld = {str(k): str(v) for k, v in doc["withheld"].items()}
        for key in SECTIONS:
            if doc[key] is None:  # null is never zero: it says why, or that it was not given
                withheld.setdefault(key, "permission")
        items: list[Item] = []
        facts: dict[str, Any] = {"withheld": withheld}
        try:
            self._platform(doc["platform"], sev, items, facts)
            if doc["new_devices"] is not None:
                facts["new_devices"] = _int(doc["new_devices"]["new"])
            if doc["dns"] is not None:
                self._dns_totals(doc["dns"], facts, withheld)
            if doc["dhcp"] is not None:
                self._dhcp_totals(doc["dhcp"], sev, warn, crit, hide, items, facts, withheld)
            if doc["ipam"] is not None:
                facts["spaces"], facts["subnets_total"] = _int(doc["ipam"]["spaces"]), _int(doc["ipam"]["subnets"])
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"unexpected answer from SpatiumDDI ({type(e).__name__})") from None

        if cfg.get("servers", True):
            await self._servers(ctx, doc, sev, items, facts, withheld)
        if doc["ipam"] is not None:
            await self._subnets(ctx, doc["ipam"], sev, warn, crit, hide, items, facts, withheld)
        if doc["alerts"] is not None:
            await self._alerts(ctx, doc["alerts"], sev, hide, items, facts)
        series = await self._graphs(ctx, doc, facts) if cfg.get("graphs") else ()
        return Snapshot(items=tuple(items), facts=facts, series=series)

    @staticmethod
    def _platform(p: Mapping[str, Any], sev: Mapping[str, Severity], items: list[Item],
                  facts: dict[str, Any]) -> None:
        health = _text(p.get("health"), 20) or "unknown"
        facts["version"] = _text(p.get("version"), 30)
        facts["health"] = health
        facts["maintenance"] = bool(p.get("maintenance_mode"))
        facts["update_available"] = bool(p.get("update_available"))
        facts["latest_version"] = _text(p.get("latest_version"), 30)
        level = Severity.OK if health == "ok" else sev["platform_degraded"] if health == "degraded" \
            else Severity.UNKNOWN
        detail = f"health {health}" + (", maintenance mode" if facts["maintenance"] else "")
        items.append(Item("platform", "SpatiumDDI", level, detail, labels={"kind": "platform"}))

    @staticmethod
    def _dns_totals(dns: Mapping[str, Any], facts: dict[str, Any], withheld: Mapping[str, str]) -> None:
        groups = _rows(dns["groups"])
        facts["dns_groups"] = [{"name": _text(g.get("name"), 40), "total": _int(g["servers_total"]),
                                "online": _int(g["servers_online"])} for g in groups[:MAX_GROUPS]]
        facts["dns_servers_total"] = sum(_int(g["servers_total"]) for g in groups)
        facts["dns_servers_online"] = sum(_int(g["servers_online"]) for g in groups)
        queries = sum(_int(g["queries_total"]) for g in groups)
        facts["dns_qps"] = round(sum(float(g["queries_per_second"]) for g in groups), 3)
        for fact, field in (("dns_servfail_pct", "servfail_rate"), ("dns_nxdomain_pct", "nxdomain_rate")):
            rated = [(g, _rate(g.get(field))) for g in groups]
            if queries and any(r is not None for _, r in rated):  # no queries: no rate, not 0 %
                facts[fact] = round(100.0 * sum(r * _int(g["queries_total"]) for g, r in rated if r is not None)
                                    / queries, 2)
        if "dns.rpz" not in withheld and dns.get("rpz_blocked_24h") is not None:
            facts["dns_blocked_24h"] = _int(dns["rpz_blocked_24h"])

    @staticmethod
    def _dhcp_totals(dhcp: Mapping[str, Any], sev: Mapping[str, Severity], warn: float, crit: float, hide: bool,
                     items: list[Item], facts: dict[str, Any], withheld: dict[str, str]) -> None:
        groups = _rows(dhcp["groups"])
        facts["dhcp_groups"] = [{"name": _text(g.get("name"), 40), "total": _int(g["servers_total"]),
                                 "online": _int(g["servers_online"])} for g in groups[:MAX_GROUPS]]
        facts["dhcp_servers_total"] = sum(_int(g["servers_total"]) for g in groups)
        facts["dhcp_servers_online"] = sum(_int(g["servers_online"]) for g in groups)
        facts["dhcp_leases"] = sum(_int(g["active_leases"]) for g in groups)
        if dhcp.get("fullest_pools") is None:
            withheld.setdefault("dhcp.pools", "permission")
            return
        pools = []
        for p in _rows(dhcp["fullest_pools"]):
            pid, pct = _id(p["pool_id"]), float(p["occupancy_percent"])
            used, total = _int(p["assigned"]), _int(p["total"])
            if hide:
                label = f"pool {pid[:8]}"
            else:
                label = " ".join(x for x in (_text(p.get("scope_name"), 40), _text(p.get("name"), 30)) if x) \
                    or f"pool {pid[:8]}"
            level = sev["usage_critical"] if pct >= crit else sev["usage_warning"] if pct >= warn else Severity.OK
            pools.append({"label": label, "pct": round(pct, 1), "used": used, "total": total,
                          "level": level.name.lower()})
            if pct >= warn:
                items.append(Item(f"pool/{pid}", label, level, f"DHCP pool {pct:.0f}% used, {used} of {total}",
                                  labels={"kind": "pool"}))
        pools.sort(key=lambda p: -p["pct"])
        facts["pools"] = pools
        if pools:
            facts["fullest_pool_pct"] = pools[0]["pct"]

    async def _servers(self, ctx: Context, doc: Mapping[str, Any], sev: Mapping[str, Severity], items: list[Item],
                       facts: dict[str, Any], withheld: dict[str, str]) -> None:
        found: list[tuple[str, str, dict[str, Any]]] = []  # (service, group name, server)
        if doc["dns"] is not None:
            for g in _rows(doc["dns"].get("groups"))[:MAX_GROUPS]:
                rows, why = await self._get(ctx, f"/dns/groups/{_id(g.get('id'))}/servers", part=True)
                if why == "permission":
                    withheld["dns.servers"] = why
                    break
                if why:  # 404: the group was deleted since the summary (a switched-off module is withheld there)
                    continue
                found += [("dns", _text(g.get("name"), 40), s) for s in _rows(rows)]
        if doc["dhcp"] is not None:
            rows, why = await self._get(ctx, "/dhcp/servers", part=True)
            if why:
                withheld["dhcp.servers"] = why
            else:
                names = {str(g.get("id")): _text(g.get("name"), 40) for g in _rows(doc["dhcp"].get("groups"))}
                found += [("dhcp", names.get(str(s.get("server_group_id")), ""), s) for s in _rows(rows)]
        hide = bool(ctx.config.get("hide_subnets", False))
        out = []
        for service, group, s in found:
            sid, name = _id(s.get("id")), _text(s.get("name"), 60) or "server"
            level, state, detail = self._server_state(service, s, sev)
            if hide:
                detail = ADDRESS.sub("[address]", detail)
            out.append({"key": f"{service}_server/{sid}", "name": name, "service": service.upper(), "group": group, "state": state,
                        "level": level.name.lower(), "detail": detail})
        out.sort(key=lambda r: (-int(Severity.parse(r["level"])), r["service"], r["name"]))
        del out[MAX_SERVERS:]  # after sorting: a server that is down is never the one left out
        items += [Item(r["key"], f"{r['service']} {r['name']}", Severity.parse(r["level"]), r["detail"],
                       labels={"kind": "server", "service": r["service"].lower()}) for r in out]
        asked = any(doc[k] is not None and f"{k}.servers" not in withheld for k in ("dns", "dhcp"))
        if asked or found:
            facts["servers"] = out

    @staticmethod
    def _server_state(service: str, s: Mapping[str, Any], sev: Mapping[str, Severity]) -> tuple[Severity, str, str]:
        """``(severity, short state word, detail)``. Maintenance and disabled are not problems; what an agent never
        reported is unknown, never ok."""
        status = _text(s.get("status"), 20)
        if s.get("maintenance_mode"):
            return Severity.OK, "maint", "maintenance mode"
        if status == "disabled" or s.get("is_enabled") is False:
            return Severity.OK, "disabled", "disabled"
        agentless = bool(s.get("is_agentless"))
        seen = s.get("last_seen_at" if service == "dns" else "agent_last_seen")
        verdict = s.get("config_apply_status")
        ha = _text(s.get("ha_state"), 40) if service == "dhcp" else ""
        when = parse_iso(seen) if seen else None
        tail = f", last seen {when:%Y-%m-%d %H:%M} UTC" if when else ""
        if status == "unreachable":
            return sev["server_down"], "down", "unreachable" + tail
        if s.get("daemon_not_serving") is True:
            why = _text(s.get("daemon_reason"), 80)
            return sev["server_down"], "down", "daemon is not serving" + (f": {why}" if why else "")
        if status == "error":
            return sev["server_error"], "error", "reports an error" + tail
        if verdict in CONFIG_FAILING:
            return sev["config_failing"], "config", f"last configuration failed ({verdict.replace('_', ' ')})"
        if ha in HA_TROUBLE:
            return sev["ha_degraded"], "ha", f"HA state {ha}"
        if status not in ("active", "syncing"):
            return Severity.UNKNOWN, "unknown", f"state {status or 'not reported'}"
        if not agentless and not seen:
            return Severity.UNKNOWN, "unknown", "the agent never reported"
        if not agentless and "daemon_not_serving" in s and s["daemon_not_serving"] is None:
            return Severity.UNKNOWN, "unknown", "daemon state never reported"
        if not agentless and not verdict:
            return Severity.UNKNOWN, "unknown", "configuration result never reported"
        return Severity.OK, status if status == "syncing" else "ok", status + (f", HA {ha}" if ha else "") + tail

    async def _subnets(self, ctx: Context, ipam: Mapping[str, Any], sev: Mapping[str, Severity], warn: float,
                       crit: float, hide: bool, items: list[Item], facts: dict[str, Any],
                       withheld: dict[str, str]) -> None:
        if ctx.config.get("subnets", True):
            rows, why = await self._get(ctx, "/ipam/subnets", part=True)
            if why:
                withheld["ipam.subnets"] = why
                return
        else:
            rows = ipam.get("tracked_subnets")
            facts["subnets_tracked_only"] = True
        found = []
        for s in _rows(rows):
            pct, total = s.get("utilization_percent"), s.get("total_ips")
            if s.get("kind") == "multicast" or not isinstance(pct, (int, float)) or not total:
                continue
            sid, net, name = _id(s.get("id")), _text(s.get("network"), 45), _text(s.get("name"), 40)
            label = f"subnet {sid[:8]}" if hide else (f"{name} {net}" if name else net)
            level = sev["usage_critical"] if pct >= crit else sev["usage_warning"] if pct >= warn else Severity.OK
            found.append((float(pct), sid, label, level, _int(s.get("allocated_ips")), _int(total)))
        found.sort(key=lambda r: (-r[0], r[2]))
        for pct, sid, label, level, used, total in found:
            if pct >= warn:
                items.append(Item(f"subnet/{sid}", label, level, f"subnet {pct:.0f}% used, {used} of {total}",
                                  labels={"kind": "subnet"}))
        facts["subnets"] = [{"label": label, "pct": round(pct, 1), "used": used, "total": total,
                             "level": level.name.lower()}
                            for pct, _, label, level, used, total in found[:MAX_LISTED]]
        if found:
            facts["fullest_subnet_pct"] = round(found[0][0], 1)

    async def _alerts(self, ctx: Context, summary: Mapping[str, Any], sev: Mapping[str, Severity], hide: bool,
                      items: list[Item], facts: dict[str, Any]) -> None:
        by = summary.get("open_by_severity")
        if not isinstance(by, dict):
            raise ValueError("unexpected answer from SpatiumDDI (alert counts)")
        facts["alerts_open"] = _int(summary.get("open_total"))
        for k in ("critical", "warning", "info"):
            facts[f"alerts_{k}"] = _int(by.get(k, 0))
        rows = summary.get("newest")
        if ctx.config.get("alerts", True):
            full, why = await self._get(ctx, "/alerts/events", {"open_only": "true", "limit": str(ALERT_PAGE)},
                                        part=True)
            if not why:
                rows = full
        out = []
        for a in _rows(rows):
            if a.get("resolved_at"):
                continue
            aid = _id(a.get("id"))
            level = sev.get(f"alert_{a.get('severity')}", sev["alert_warning"])
            kind = _text(a.get("subject_type"), 30)
            title, message = _text(a.get("subject_display"), 80), _text(a.get("message"), 200)
            if hide:
                if kind in SAFE_SUBJECTS:
                    title, message = ADDRESS.sub("[address]", title), ADDRESS.sub("[address]", message)
                else:
                    title, message = f"{kind.replace('_', ' ') or 'alert'} {aid[:8]}", "alert open (text hidden)"
            at = parse_iso(a.get("fired_at"))
            out.append(Item(f"alert/{aid}", title or "alert", level, message,
                            since=at.timestamp() if at else None, labels={"kind": "alert", "subject": kind}))
        out.sort(key=lambda i: (-int(i.severity), -(i.since or 0.0), i.key))
        items.extend(out[:MAX_LISTED])

    async def _graphs(self, ctx: Context, doc: Mapping[str, Any], facts: dict[str, Any]) -> tuple[Series, ...]:
        """Optional history; a part that is missing or changed is left out and does not fail the source."""
        series: list[Series] = []
        facts["graphs"] = True
        for service, field, name, unit, scale in (("dns", "queries_total", "dns.queries", "q/s", 1.0),
                                                  ("dhcp", "ack", "dhcp.acks", "ack/min", 60.0)):
            if doc[service] is None:
                continue
            try:
                body, why = await self._get(ctx, f"/metrics/{service}/timeseries", {"window": "24h"}, part=True)
            except (ConnectionError, TimeoutError, ValueError):  # an HTTP 5xx or an answer that is not JSON
                continue
            if why or not isinstance(body, dict) or not isinstance(body.get("points"), list):
                continue
            points = []
            for p in body["points"]:
                if not isinstance(p, dict):
                    continue
                at, covered, count = parse_iso(p.get("t")), p.get("covered_seconds"), p.get(field)
                if at and isinstance(covered, (int, float)) and covered > 0 and isinstance(count, (int, float)):
                    points.append((at.timestamp(), round(scale * count / covered, 3)))
            points.sort()
            if points:
                series.append(Series(name, unit, tuple(points)))
                facts[f"{service}_history"] = [v for _, v in points][-MAX_LISTED * 3:]
        return tuple(series)

    async def test(self, ctx: Context) -> str:
        doc = await self._summary(ctx)
        hidden = sorted(k for k, v in doc["withheld"].items() if v != "module_disabled")
        note = f"; not permitted: {', '.join(hidden)}" if hidden else ""
        return f"connected; SpatiumDDI {_text(doc['platform'].get('version'), 30) or '?'}{note}"


# ---- widgets ------------------------------------------------------------------------------------------------

_LEVEL_FG = {"ok": C_GREEN, "info": C_CYAN, "warn": C_YELLOW, "crit": C_RED, "unknown": C_GREY}


def _why(view: SourceView, *keys: str) -> str:
    """The words for the first of ``keys`` that is withheld, or ""."""
    w = view.facts.get("withheld") or {}
    for k in keys:
        if k in w:
            return WITHHELD_WORD.get(str(w[k]), "not permitted")
    return ""


def _stale(view: SourceView, canvas: Canvas) -> Canvas:
    """A source that is not fresh says so on the first row; the rest of the widget goes below."""
    if view.status.state.value == "fresh" or canvas.h < 2:
        return canvas
    age = f" (data {fmt_age(view.age)} old)" if view.age is not None else ""
    canvas.text_ellipsis(0, 0, f"{view.status.state.value.upper()}{age}", canvas.w, C_YELLOW)
    return canvas.sub(0, 1, canvas.w, canvas.h - 1)


class SummaryWidget:
    """Health, DNS and DHCP servers, queries, leases, pools and open alerts; tiles, or one line each when small."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def _tiles(self, view: SourceView) -> list[Tile]:
        f = view.facts
        out: list[Tile] = []

        def part(label: str, why: str, value: str | None, fg: int = C_WHITE, note: str = "") -> None:
            if why:
                out.append(Tile(label, "n/a", C_DIM, why))
            else:
                out.append(Tile(label, "--" if value is None else value, fg, note))

        health = str(f.get("health"))
        part("health", "", health, C_GREEN if health == "ok" else C_YELLOW,
             "maintenance" if f.get("maintenance") else "update available" if f.get("update_available") else "")
        for key, label in (("dns", "DNS up"), ("dhcp", "DHCP up")):
            up, total = f.get(f"{key}_servers_online"), f.get(f"{key}_servers_total")
            part(label, _why(view, key), None if up is None else f"{up}/{total}",
                 C_GREEN if up == total else C_YELLOW)
        sf = f.get("dns_servfail_pct")
        part("queries/s", _why(view, "dns"), None if "dns_qps" not in f else fmt_num(f["dns_qps"]), C_WHITE,
             "" if sf is None else f"SERVFAIL {sf:g}%")
        part("blocked 24h", _why(view, "dns", "dns.rpz"),
             None if "dns_blocked_24h" not in f else fmt_num(f["dns_blocked_24h"]))
        part("leases", _why(view, "dhcp"), None if "dhcp_leases" not in f else fmt_num(f["dhcp_leases"]))
        pct = f.get("fullest_pool_pct")
        part("fullest pool", _why(view, "dhcp", "dhcp.pools"), None if pct is None else f"{pct:.0f}%")
        n, bad = f.get("alerts_open"), f.get("alerts_critical")
        part("open alerts", _why(view, "alerts"), None if n is None else str(n),
             C_RED if bad else C_YELLOW if n else C_GREEN, f"{bad} critical" if bad else "")
        part("new devices", _why(view, "new_devices"),
             None if "new_devices" not in f else str(f["new_devices"]))
        return out

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "health" not in view.facts:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        tiles = self._tiles(view)
        cols = max(1, canvas.w // 16)
        if canvas.h >= 3 * -(-len(tiles) // cols):
            draw_tiles(canvas, tiles, 16)
            return
        rows = tiles[: canvas.h]
        for y, t in enumerate(rows):
            canvas.text_ellipsis(0, y, t.label, 13, C_DIM)
            canvas.text_ellipsis(14, y, t.value, canvas.w - 14, t.fg, bold=True)
            x = 14 + len(t.value) + 2
            if t.note and x < canvas.w:
                canvas.text_ellipsis(x, y, t.note, canvas.w - x, C_DIM)
        if len(tiles) > len(rows) and canvas.h:
            canvas.text_ellipsis(max(0, canvas.w - 4), canvas.h - 1, f"+{len(tiles) - len(rows)}", 4, C_DIM)


SERVER_COLUMNS = (Column("STATE", 8, 10), Column("TYPE", 4, 6), Column("SERVER", 8, 9), Column("GROUP", 5, 2),
                  Column("DETAIL", 12, 4))


class ServersWidget:
    """Every DNS and DHCP server, worst first (group counts when the servers are not asked for)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "health" not in f:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        notes = [f"{k.upper()}: {w}" for k in ("dns", "dhcp") if (w := _why(view, k, f"{k}.servers"))]
        rows: list[tuple[Any, ...]] = []
        if isinstance(f.get("servers"), list):
            for s in f["servers"]:
                fg = _LEVEL_FG.get(s["level"], C_GREY)
                rows.append((Cell(s["state"].upper(), fg, True), s["service"], Cell(s["name"], C_WHITE), s["group"],
                             s["detail"]))
            columns = SERVER_COLUMNS
        else:
            for k in ("dns", "dhcp"):
                for g in f.get(f"{k}_groups") or []:
                    fg = C_GREEN if g["online"] == g["total"] else C_YELLOW
                    rows.append((Cell(f"{g['online']}/{g['total']}", fg, True), k.upper(), Cell(g["name"], C_WHITE)))
            columns = (Column("ONLINE", 6, 10), Column("TYPE", 4, 6), Column("GROUP", 8, 9))
        if notes and canvas.h > 1:
            canvas.text_ellipsis(0, canvas.h - 1, ", ".join(notes), canvas.w, C_DIM)
            canvas = canvas.sub(0, 0, canvas.w, canvas.h - 1)
        if rows:
            draw_table(canvas, columns, rows)
        else:
            canvas.text_ellipsis(0, 0, ", ".join(notes) or "no servers", canvas.w, C_GREY)


class _UsageWidget:
    """Fullest first, one bar each."""

    fact = ""
    section = ""
    keys: tuple[str, ...] = ()
    empty = ""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "health" not in view.facts:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        why = _why(view, *self.keys)
        rows = view.facts.get(self.fact)
        if why or not rows:
            canvas.text_ellipsis(0, 0, f"{self.section}: {why}" if why else self.empty, canvas.w, C_GREY)
            return
        bar_w = max(4, min(24, canvas.w // 4))
        table = [(Cell(r["label"], C_WHITE),
                  MeterCell(f"{r['pct']:3.0f}%", _LEVEL_FG.get(r["level"], C_GREY) if r["level"] != "ok" else C_GREEN,
                            fraction=r["pct"] / 100, width=bar_w), f"{r['used']}/{r['total']}") for r in rows]
        draw_table(canvas, (Column(self.section.upper(), 12, 9), Column("USED", bar_w + 5, 8),
                            Column("ADDRESSES", 9, 2, "r")), table)


class SubnetsWidget(_UsageWidget):
    fact, section, keys, empty = "subnets", "subnet", ("ipam", "ipam.subnets"), "no subnets"


class PoolsWidget(_UsageWidget):
    fact, section, keys, empty = "pools", "pool", ("dhcp", "dhcp.pools"), "no dynamic pools"


class AlertsWidget:
    """The open alerts of SpatiumDDI, worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "health" not in view.facts:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        why = _why(view, "alerts")
        items = [i for i in view.items if i.labels.get("kind") == "alert"]
        if why or not items:
            canvas.text_ellipsis(0, 0, f"alerts: {why}" if why else "no open alerts", canvas.w,
                                 C_GREY if why else C_GREEN)
            return
        items.sort(key=lambda i: (-int(i.severity), -(i.since or 0.0)))
        rows = [(Cell(SEV_WORD[i.severity], SEV_FG.get(i.severity, C_GREY), True), Cell(i.title, C_WHITE),
                 fmt_age(view.now - i.since) if i.since else "-", i.detail) for i in items]
        total = view.facts.get("alerts_open", len(items))
        if total > len(items) and canvas.h > 2:
            canvas.text_ellipsis(0, canvas.h - 1, f"{total} open in all", canvas.w, C_DIM)
            canvas = canvas.sub(0, 0, canvas.w, canvas.h - 1)
        draw_table(canvas, (Column("SEV", 4, 10), Column("SUBJECT", 10, 9), Column("AGE", 3, 7, "r"),
                            Column("MESSAGE", 12, 3)), rows)


def _fit(values: list[float], w: int) -> list[float]:
    """At most ``w`` values for the whole period (the mean of each slice), so a narrow box still shows all of it."""
    n = len(values)
    if w <= 0 or n <= w:
        return values
    parts = [values[i * n // w:(i + 1) * n // w] for i in range(w)]
    return [sum(p) / len(p) for p in parts]


class TrafficWidget:
    """DNS queries per second and DHCP acknowledgements per minute of the last 24 hours (option ``graphs``)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "health" not in view.facts:
            notice(canvas, view, "no data")
            return
        canvas = _stale(view, canvas)
        y = 0
        for key, label, unit in (("dns", "DNS queries", "q/s"), ("dhcp", "DHCP ACKs", "ack/min")):
            if y >= canvas.h:
                break
            values = view.facts.get(f"{key}_history")
            why = _why(view, key)
            text = why or (f"{fmt_num(values[-1])} {unit}, peak {fmt_num(max(values))} {unit}" if values
                           else "no history" if view.facts.get("graphs") else "no history (option graphs)")
            canvas.text_ellipsis(0, y, label, 13, C_DIM)
            canvas.text_ellipsis(14, y, text, canvas.w - 14, C_GREY if why or not values else C_WHITE)
            if values and not why and y + 1 < canvas.h:
                spark(canvas, 0, y + 1, canvas.w, _fit(values, canvas.w), unit=unit)
            y += 3


SpatiumDdiPlugin.widgets = {"summary": SummaryWidget, "servers": ServersWidget, "subnets": SubnetsWidget,
                            "pools": PoolsWidget, "alerts": AlertsWidget, "traffic": TrafficWidget,
                            "problems": ProblemsWidget}
SummaryWidget.size_hints = SizeHints((40, 8), (64, 9), (100, 16), "both")
ServersWidget.size_hints = SizeHints((40, 4), (80, 10), None, "both")
SubnetsWidget.size_hints = SizeHints((40, 4), (70, 10), None, "both")
PoolsWidget.size_hints = SizeHints((40, 4), (70, 8), None, "both")
AlertsWidget.size_hints = SizeHints((40, 4), (90, 10), None, "both")
TrafficWidget.size_hints = SizeHints((40, 6), (80, 6), (160, 12), "both")
