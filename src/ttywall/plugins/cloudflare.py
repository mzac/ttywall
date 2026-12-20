"""cloudflare plugin: zone status, Cloudflare Tunnel health, optional edge certificates, SSL mode, DNS record count,
DNS record checks and traffic of the last 24 hours through the Cloudflare API v4 (docs/plugins/cloudflare.md).
Read-only: GET requests, plus one fixed GraphQL analytics *query* (POST is how GraphQL takes a query; the text is a
constant here, never a mutation), with an API token that has read permissions."""

from __future__ import annotations

import ipaddress
import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

from ttywall.plugin_api import AuthError, Canvas, Context, Plugin, SizeHints, Snapshot, SourceView, TermProfile
import ttywall.plugins._uptime as U
from ttywall.plugins._common import (C_CYAN, C_GREY, C_RED, C_WHITE, C_YELLOW, fmt_num, notice, parse_iso, read_capped,
                                     spark)

# a paused zone is a warning (issue #53); the same key covers a tunnel that never connected
SEVERITY_DEFAULTS = {"down": "crit", "grace": "warn", "pending": "warn", "paused": "warn"}
MAX_BODY = 8 * 1024 * 1024
MAX_PAGES = 20
PER_PAGE = 50
ZONE_STATES = {"active": "up", "pending": "pending", "initializing": "pending", "paused": "paused",
               "moved": "down", "deleted": "down"}
TUNNEL_STATES = {"healthy": "up", "degraded": "grace", "down": "down", "inactive": "paused"}
# identifiers that go into a request path (account_id option, ids from the API): no "/", "..", "?" or "%"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HOURS = 24
MAX_TRAFFIC_ZONES = 20
# the only GraphQL text this plugin sends: a read of the hourly HTTP request totals of one zone
TRAFFIC_QUERY = (
    "query ($zone: string!, $since: Time!, $until: Time!) { viewer { zones(filter: {zoneTag: $zone}) { "
    "httpRequests1hGroups(limit: 25, filter: {datetime_geq: $since, datetime_lt: $until}, orderBy: [datetime_ASC]) "
    "{ dimensions { datetime } sum { requests bytes threats } } } } }")
TRAFFIC_PARTS = ("requests", "bytes", "threats")


def _ident(value: Any, what: str) -> str:
    text = str(value or "")
    if not ID_RE.match(text):
        raise ValueError(f"unexpected {what} id from Cloudflare")
    return text


def _word(value: Any) -> str:
    """A status word from the API for a detail column: printable, short."""
    return "".join(c for c in str(value) if c.isprintable())[:30] or "?"


def _stamp(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _same_content(rtype: str, got: Any, want: str) -> bool:
    """Record content equal to the expected value: addresses compared as addresses (2001:db8::1 equals its long
    form), host names without case and trailing dot, anything else exactly."""
    if rtype in ("A", "AAAA"):
        try:
            return ipaddress.ip_address(str(got)) == ipaddress.ip_address(want)
        except ValueError:
            return False
    if rtype in ("CNAME", "NS", "PTR"):
        return str(got).rstrip(".").lower() == want.rstrip(".").lower()
    return str(got) == want


class CloudflarePlugin(Plugin):
    api = 1
    name = "cloudflare"
    title = "Cloudflare"
    category = "monitoring"
    summary = "Zones, edge certificates, tunnels, DNS records and traffic from Cloudflare."
    keywords = ('cdn', 'dns', 'tunnel', 'cloudflared', 'zone')
    default_interval = 120.0
    secrets = {"api_token": "API token with read-only permissions (Zone: Zone Read, DNS Read, SSL and Certificates Read, Zone Settings Read, Analytics Read; Account: Cloudflare Tunnel Read)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": "https://api.cloudflare.com", "title": "API URL",
                    "description": "The Cloudflare API; change only for a test double",
                    "x-ttywall": {"order": 1, "advanced": True}},
            "zones": {"type": "boolean", "default": True, "title": "Zones",
                      "description": "Show the status of the zones the token can read", "x-ttywall": {"order": 2}},
            "tunnels": {"type": "boolean", "default": True, "title": "Tunnels",
                        "description": "Show the health of Cloudflare Tunnels (needs Cloudflare Tunnel Read)",
                        "x-ttywall": {"order": 3}},
            "account_id": {"type": "string", "maxLength": 64, "pattern": "^[A-Za-z0-9_-]*$", "title": "Account ID",
                           "description": "Only this account for tunnels; empty: every account the token can read",
                           "x-ttywall": {"order": 4}},
            "zone_names": {"type": "array", "items": {"type": "string", "maxLength": 253}, "maxItems": 100,
                           "title": "Zone filter",
                           "description": "Only these zones (names, e.g. example.com); empty: all readable zones",
                           "x-ttywall": {"order": 5}},
            "records": {"type": "array", "maxItems": 50, "title": "DNS records to check",
                        "description": "Records that must exist (and, with content, match); a missing one is a problem",
                        "items": {"type": "object", "additionalProperties": False, "required": ["name"],
                                  "properties": {
                                      "name": {"type": "string", "maxLength": 253, "title": "Name",
                                               "description": "Full record name, e.g. www.example.com"},
                                      "type": {"type": "string", "maxLength": 10, "title": "Type",
                                               "description": "A, AAAA, CNAME, ...; empty: any type"},
                                      "content": {"type": "string", "maxLength": 512, "title": "Content",
                                                  "description": "Expected value; empty: only check it exists"}}},
                        "x-ttywall": {"order": 6}},
            "certificates": {"type": "boolean", "default": False, "title": "Edge certificates",
                             "description": "Check the expiry of each active zone's edge certificates "
                                            "(needs SSL and Certificates Read)", "x-ttywall": {"order": 7}},
            "cert_warn_days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 14,
                               "title": "Certificate warning (days)",
                               "description": "An edge certificate expiring within this many days is a problem",
                               "x-ttywall": {"order": 8, "advanced": True}},
            "ssl_mode": {"type": "boolean", "default": False, "title": "SSL mode",
                         "description": "Show each zone's SSL/TLS encryption mode (off, flexible, full, strict) "
                                        "(needs Zone Settings Read)", "x-ttywall": {"order": 9}},
            "dns_count": {"type": "boolean", "default": False, "title": "DNS record count",
                          "description": "Show how many DNS records each zone has (needs DNS Read)",
                          "x-ttywall": {"order": 10}},
            "traffic": {"type": "boolean", "default": False, "title": "Traffic",
                        "description": "Requests, bandwidth and threats of the last 24 hours per zone, for the "
                                       "traffic widget (needs Analytics Read)", "x-ttywall": {"order": 11}},
            "traffic_interval": {"type": "integer", "minimum": 60, "maximum": 3600, "default": 300,
                                 "title": "Traffic refresh (seconds)",
                                 "description": "How often the traffic numbers are fetched again (hourly totals)",
                                 "x-ttywall": {"order": 12, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each state means here",
                         "properties": {k: {"enum": U.SEV_CHOICES, "default": d, "title": f"state {k}"}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 13, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        # zone id -> (fetched at, traffic row); hourly totals change slowly, so they are not fetched on every poll
        self._traffic: dict[str, tuple[float, dict[str, Any]]] = {}

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]] | None = None,
                   need: str = "Zone Read", single: bool = False) -> dict[str, Any]:
        token = ctx.secret("api_token", required=True) or ""
        base = str(ctx.config.get("url") or "https://api.cloudflare.com").rstrip("/")
        query = urlencode(params or [])
        async with ctx.http().get(f"{base}/client/v4{path}" + (f"?{query}" if query else ""),
                                  headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Cloudflare rejected the API token (HTTP {r.status}); it needs {need}")
            if r.status != 200:
                raise ConnectionError(f"Cloudflare answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Cloudflare answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Cloudflare answered non-JSON") from None
        if not isinstance(body, dict) or body.get("success") is not True \
                or not isinstance(body.get("result"), dict if single else list):
            raise ValueError("unexpected answer from Cloudflare")
        return body

    async def _pages(self, ctx: Context, path: str, params: list[tuple[str, str]],
                     need: str = "Zone Read") -> list[Mapping[str, Any]]:
        out: list[Mapping[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            body = await self._get(ctx, path, [*params, ("per_page", str(PER_PAGE)), ("page", str(page))], need)
            out += [x for x in body["result"] if isinstance(x, dict)]
            info = body.get("result_info")
            total = info.get("total_pages") if isinstance(info, dict) else 1
            if not isinstance(total, int) or page >= total:
                break
        return out

    async def _zones(self, ctx: Context) -> list[Mapping[str, Any]]:
        zones = await self._pages(ctx, "/zones", [])
        want = self._wanted(ctx)
        return [z for z in zones if not want or str(z.get("name", "")).lower() in want]

    @staticmethod
    def _wanted(ctx: Context) -> list[str]:
        return list(dict.fromkeys(str(n).lower().rstrip(".") for n in ctx.config.get("zone_names") or [] if n))

    async def _accounts(self, ctx: Context) -> list[str]:
        if ctx.config.get("account_id"):
            return [_ident(ctx.config["account_id"], "account")]
        accounts = await self._pages(ctx, "/accounts", [], "Account Settings Read (or set account_id)")
        return [_ident(a["id"], "account") for a in accounts if a.get("id")]

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        records = [r for r in ctx.config.get("records") or [] if isinstance(r, dict)]
        mons: list[dict[str, str]] = []
        zones: list[Mapping[str, Any]] = []
        if ctx.config.get("zones", True) or records or ctx.config.get("traffic"):
            zones = await self._zones(ctx)
        zone_facts: list[dict[str, Any]] = []
        if ctx.config.get("zones", True):
            for z in zones:
                status = str(z.get("status"))
                # a status this plugin does not know yet is a warning, not a failed source
                state = "paused" if z.get("paused") else ZONE_STATES.get(status, "pending")
                plan = z.get("plan")
                plan_name = _word(plan.get("name")) if isinstance(plan, dict) and plan.get("name") else ""
                info: dict[str, Any] = {"name": _word(z.get("name"))[:30], "status": "paused" if z.get("paused")
                                        else _word(status), "plan": plan_name}
                extra: list[str] = []
                # a moved or deleted zone has no settings or records left to read
                readable = state != "down"
                if readable and ctx.config.get("ssl_mode"):
                    info["ssl"] = await self._ssl_mode(ctx, z)
                    extra.append(f"SSL {info['ssl']}")
                if readable and ctx.config.get("dns_count"):
                    info["records"] = await self._dns_count(ctx, z)
                    if info["records"] is not None:
                        extra.append(f"{info['records']} record{'s' if info['records'] != 1 else ''}")
                zone_facts.append(info)
                first = plan_name if state == "up" else ("paused" if z.get("paused") else _word(status))
                mons.append({"name": f"zone {z.get('name')}", "state": state,
                             "detail": ", ".join(x for x in (first, *extra) if x)})
            seen = {str(z.get("name", "")).lower() for z in zones}
            for name in self._wanted(ctx):
                if name not in seen:
                    mons.append({"name": f"zone {name}", "state": "down", "detail": "not found or not readable"})
            if ctx.config.get("certificates"):
                for z in zones:
                    if not z.get("paused") and z.get("status") == "active":
                        mons.append(await self._certificate(ctx, z))
        if ctx.config.get("tunnels", True):
            for acc in await self._accounts(ctx):
                for t in await self._pages(ctx, f"/accounts/{acc}/cfd_tunnel", [("is_deleted", "false")],
                                           "Cloudflare Tunnel Read (or turn tunnels off)"):
                    status = str(t.get("status"))
                    state = TUNNEL_STATES.get(status, "pending")
                    conns = t.get("connections")
                    n = len(conns) if isinstance(conns, list) else 0
                    detail = f"{n} connection{'s' if n != 1 else ''}"
                    if status not in TUNNEL_STATES:
                        detail = f"{_word(status)}, {detail}"
                    mons.append({"name": f"tunnel {t.get('name') or t.get('id')}", "state": state,
                                 "detail": detail if state != "up" else ""})
        for rec in records:
            mons.append(await self._record(ctx, zones, rec))
        items, facts = U.monitor_items("cloudflare", mons, sev, self._now())
        if zone_facts:
            facts["zones"] = zone_facts[:U.MAX_LISTED]
        if ctx.config.get("traffic"):
            facts["traffic"] = await self._traffic_rows(ctx, zones)
        return Snapshot(items=tuple(items), facts=facts)

    async def _ssl_mode(self, ctx: Context, zone: Mapping[str, Any]) -> str:
        """The zone's SSL/TLS encryption mode (``off``, ``flexible``, ``full``, ``strict``)."""
        res = (await self._get(ctx, f"/zones/{_ident(zone.get('id'), 'zone')}/settings/ssl", None,
                               "Zone Settings Read (or turn ssl_mode off)", single=True))["result"]
        return _word(res.get("value"))[:12]

    async def _dns_count(self, ctx: Context, zone: Mapping[str, Any]) -> int | None:
        """How many DNS records the zone has: one record asked for, the total read from ``result_info``."""
        body = await self._get(ctx, f"/zones/{_ident(zone.get('id'), 'zone')}/dns_records", [("per_page", "1")],
                               "DNS Read (or turn dns_count off)")
        info = body.get("result_info")
        n = info.get("total_count") if isinstance(info, dict) else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None

    async def _traffic_rows(self, ctx: Context, zones: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Hourly requests, bytes and threats of the last 24 hours for the first ``MAX_TRAFFIC_ZONES`` active
        zones, each fetched again after ``traffic_interval`` seconds."""
        now = self._now()
        every = float(ctx.config.get("traffic_interval") or 300)
        rows: list[dict[str, Any]] = []
        keep: dict[str, tuple[float, dict[str, Any]]] = {}
        active = [z for z in zones if not z.get("paused") and z.get("status") == "active"][:MAX_TRAFFIC_ZONES]
        for z in active:
            zid = _ident(z.get("id"), "zone")
            cached = self._traffic.get(zid)
            if cached is None or now - cached[0] >= every or now < cached[0]:
                cached = (now, await self._zone_traffic(ctx, zid, _word(z.get("name"))[:30], now))
            keep[zid] = cached
            rows.append(cached[1])
        self._traffic = keep
        return rows

    async def _zone_traffic(self, ctx: Context, zid: str, name: str, now: float) -> dict[str, Any]:
        top = int(now // 3600) * 3600  # start of the current hour; the last bucket is the hour so far
        since = top - (HOURS - 1) * 3600
        token = ctx.secret("api_token", required=True) or ""
        base = str(ctx.config.get("url") or "https://api.cloudflare.com").rstrip("/")
        payload = {"query": TRAFFIC_QUERY, "variables": {"zone": zid, "since": _stamp(since), "until": _stamp(now)}}
        need = "Analytics Read (or turn traffic off)"
        async with ctx.http().request("POST", f"{base}/client/v4/graphql", json=payload,
                                      headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Cloudflare rejected the API token (HTTP {r.status}); it needs {need}")
            if r.status != 200:
                raise ConnectionError(f"Cloudflare answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Cloudflare answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Cloudflare answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Cloudflare")
        row: dict[str, Any] = {"zone": name, **{p: [0] * HOURS for p in TRAFFIC_PARTS}}
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0] if isinstance(errors[0], dict) else {}
            ext = first.get("extensions") if isinstance(first.get("extensions"), dict) else {}
            text = _word(first.get("message"))
            if ext.get("code") == "authz" or "not authorized" in text.lower():
                raise AuthError(f"Cloudflare refused the analytics query; the token needs {need}")
            # e.g. a plan that cannot query this range: the zone shows the reason, the rest still works
            return {"zone": name, "error": text[:30]}
        try:
            groups = body["data"]["viewer"]["zones"][0]["httpRequests1hGroups"]
        except (KeyError, IndexError, TypeError):
            groups = None
        if not isinstance(groups, list):
            return {"zone": name, "error": "no analytics"}
        for g in groups:
            dims, total = (g.get("dimensions"), g.get("sum")) if isinstance(g, dict) else (None, None)
            dt = parse_iso(dims.get("datetime")) if isinstance(dims, dict) else None
            if dt is None or not isinstance(total, dict):
                continue
            slot = int((dt.timestamp() - since) // 3600)
            if 0 <= slot < HOURS:
                for p in TRAFFIC_PARTS:
                    v = total.get(p)
                    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                        row[p][slot] = int(v)
        return row

    async def _record(self, ctx: Context, zones: list[Mapping[str, Any]], rec: Mapping[str, Any]) -> dict[str, str]:
        name = str(rec["name"]).lower().rstrip(".")
        rtype = str(rec.get("type") or "").upper()
        label = f"dns {name}" + (f" {rtype}" if rtype else "")
        owners = [z for z in zones if name == str(z.get("name")).lower() or name.endswith("." + str(z.get("name")).lower())]
        if not owners:
            return {"name": label, "state": "down", "detail": "zone not readable"}
        zone = max(owners, key=lambda z: len(str(z.get("name"))))
        params = [("name", name), ("per_page", "100")] + ([("type", rtype)] if rtype else [])
        found = (await self._get(ctx, f"/zones/{_ident(zone.get('id'), 'zone')}/dns_records", params,
                                 "DNS Read"))["result"]
        found = [r for r in found if isinstance(r, dict)]
        if not found:
            return {"name": label, "state": "down", "detail": "missing"}
        want = str(rec.get("content") or "").strip()
        if want and not any(_same_content(str(r.get("type") or rtype).upper(), r.get("content"), want) for r in found):
            return {"name": label, "state": "grace", "detail": "content differs"}
        return {"name": label, "state": "up", "detail": ""}

    async def _certificate(self, ctx: Context, zone: Mapping[str, Any]) -> dict[str, str]:
        """The earliest expiry among the active certificates of the zone's active certificate packs."""
        label = f"cert {zone.get('name')}"
        packs = await self._pages(ctx, f"/zones/{_ident(zone.get('id'), 'zone')}/ssl/certificate_packs", [],
                                  "SSL and Certificates Read (or turn certificates off)")
        ends = [dt.timestamp() for p in packs if p.get("status") == "active"
                for c in (p.get("certificates") if isinstance(p.get("certificates"), list) else [])
                if isinstance(c, dict) and c.get("status", "active") == "active"
                and (dt := parse_iso(c.get("expires_on"))) is not None]
        if not ends:
            return {"name": label, "state": "pending", "detail": "no active edge certificate"}
        days = (min(ends) - self._now()) / 86400
        if days < 0:
            return {"name": label, "state": "down", "detail": "expired"}
        warn = int(ctx.config.get("cert_warn_days") or 14)
        text = f"expires in {int(days)} d"
        return {"name": label, "state": "grace" if days < warn else "up", "detail": text}

    async def test(self, ctx: Context) -> str:
        n = len(await self._zones(ctx))
        return f"connected; {n} zone{'s' if n != 1 else ''}"


class TrafficWidget:
    """Requests, bandwidth and threats of the last 24 hours per zone: totals and hourly sparklines. Option ``max``
    limits the zones (the busiest first)."""

    size_hints = SizeHints((40, 4), (100, 10), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("traffic")
        if not isinstance(rows, list):
            notice(canvas, view, "traffic off" if view.facts else "no data")
            return
        rows = [r for r in rows if isinstance(r, dict)]
        if not rows:
            notice(canvas, view, "no active zone")
            return
        rows.sort(key=lambda r: (-sum(r.get("requests") or [0]), str(r.get("zone"))))
        if self.max:
            rows = rows[: self.max]
        w = canvas.w
        num, thr = 7, 7
        name_w = max(6, min(24, max(len(str(r.get("zone", ""))) for r in rows), w // 4))
        rest = w - name_w - 2 * num - thr - 4
        sp = min(HOURS, (rest - 2) // 2) if rest >= 12 else 0
        # x positions: name, requests (+ spark), bytes (+ spark), threats
        xr = name_w + 1
        xb = xr + num + (sp + 1 if sp else 0) + 1
        xt = xb + num + (sp + 1 if sp else 0) + 1
        show_thr = xt + thr <= w
        if w < xb + num:
            xb = -1
        canvas.text_ellipsis(0, 0, "ZONE", name_w, C_GREY)
        req_w = (xb - xr - 1) if xb >= 0 else w - xr
        canvas.text_ellipsis(xr, 0, "REQUESTS 24h" if req_w >= 12 else "REQS", max(0, req_w), C_GREY)
        if xb >= 0:
            byt_w = (xt - xb - 1) if show_thr else w - xb
            canvas.text_ellipsis(xb, 0, "BANDWIDTH" if byt_w >= 9 else "BYTES", max(0, byt_w), C_GREY)
        if show_thr:
            canvas.text_ellipsis(xt, 0, "THREATS", thr, C_GREY)
        for y, r in enumerate(rows, start=1):
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, str(r.get("zone", "?")), name_w, C_WHITE)
            if r.get("error"):
                canvas.text_ellipsis(xr, y, str(r["error"]), max(0, w - xr), C_YELLOW)
                continue
            req, byt, bad = (r.get(p) if isinstance(r.get(p), list) else [] for p in TRAFFIC_PARTS)
            canvas.text_ellipsis(xr, y, fmt_num(sum(req)).rjust(num), num, C_WHITE)
            if sp:
                spark(canvas, xr + num + 1, y, sp, req, C_CYAN)
            if xb >= 0:
                canvas.text_ellipsis(xb, y, fmt_num(sum(byt), "B").rjust(num), num, C_WHITE)
                if sp:
                    spark(canvas, xb + num + 1, y, sp, byt, C_CYAN)
            if show_thr:
                n = sum(bad)
                canvas.text_ellipsis(xt, y, fmt_num(n).rjust(thr), thr, C_RED if n else C_GREY)


CloudflarePlugin.widgets = {**U.widgets(), "traffic": TrafficWidget}
