"""cloudflare plugin: zone status, Cloudflare Tunnel health and optional DNS record checks through the Cloudflare
API v4 (docs/plugins/cloudflare.md). Read-only: only GET requests with an API token that has read permissions."""

from __future__ import annotations

import ipaddress
import json
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._uptime as U
from ttywall.plugins._common import parse_iso, read_capped

SEVERITY_DEFAULTS = {"down": "crit", "grace": "warn", "pending": "warn", "paused": "info"}
MAX_BODY = 8 * 1024 * 1024
MAX_PAGES = 20
PER_PAGE = 50
ZONE_STATES = {"active": "up", "pending": "pending", "initializing": "pending", "paused": "paused",
               "moved": "down", "deleted": "down"}
TUNNEL_STATES = {"healthy": "up", "degraded": "grace", "down": "down", "inactive": "paused"}
# identifiers that go into a request path (account_id option, ids from the API): no "/", "..", "?" or "%"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _ident(value: Any, what: str) -> str:
    text = str(value or "")
    if not ID_RE.match(text):
        raise ValueError(f"unexpected {what} id from Cloudflare")
    return text


def _word(value: Any) -> str:
    """A status word from the API for a detail column: printable, short."""
    return "".join(c for c in str(value) if c.isprintable())[:30] or "?"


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
    summary = "Zones, edge certificates, tunnels and DNS records from Cloudflare."
    keywords = ('cdn', 'dns', 'tunnel', 'cloudflared', 'zone')
    default_interval = 120.0
    secrets = {"api_token": "API token with read-only permissions (Zone: Zone Read, DNS Read, SSL and Certificates Read; Account: Cloudflare Tunnel Read)"}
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
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each state means here",
                         "properties": {k: {"enum": U.SEV_CHOICES, "default": d, "title": f"state {k}"}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def _get(self, ctx: Context, path: str, params: list[tuple[str, str]] | None = None,
                   need: str = "Zone Read") -> dict[str, Any]:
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
        if not isinstance(body, dict) or body.get("success") is not True or not isinstance(body.get("result"), list):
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
        if ctx.config.get("zones", True) or records:
            zones = await self._zones(ctx)
        if ctx.config.get("zones", True):
            for z in zones:
                status = str(z.get("status"))
                # a status this plugin does not know yet is a warning, not a failed source
                state = "paused" if z.get("paused") else ZONE_STATES.get(status, "pending")
                plan = z.get("plan")
                plan_name = _word(plan.get("name")) if isinstance(plan, dict) and plan.get("name") else ""
                mons.append({"name": f"zone {z.get('name')}", "state": state,
                             "detail": plan_name if state == "up" else ("paused" if z.get("paused") else _word(status))})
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
        return Snapshot(items=tuple(items), facts=facts)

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


CloudflarePlugin.widgets = U.widgets()
