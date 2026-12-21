"""technitium plugin: Technitium DNS Server state, query statistics and zone health (docs/plugins/technitium.md).

Read-only: only ``GET /api/dashboard/stats/get``, ``/api/zones/list`` and ``/api/settings/get``. Never changes a
setting, a zone or the blocking state.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._dnsblock as D
from ttywall.plugins._common import parse_iso

# dns_down is not an option here: when the API answers, the server runs (an unreachable server is a failed
# source); the key stays because the shared protection_items() reads it.
SEVERITY_DEFAULTS = {"protection_off": "warn", "protection_long": "crit", "dns_down": "crit",
                     "zone_expired": "crit", "zone_sync_failed": "warn", "zone_notify_failed": "warn"}
MAX_ZONE_ITEMS = 50


class TechnitiumPlugin(Plugin):
    api = 1
    name = "technitium"
    title = "Technitium DNS"
    category = "dns"
    summary = "Technitium DNS Server blocking, queries, blocked share and zone health."
    keywords = ('dns', 'ad blocker', 'filter', 'zones')
    default_interval = 60.0
    secrets = {"token": "API token of a Technitium user with view-only access (Dashboard, Zones, Settings)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Technitium URL",
                    "description": "Base URL of the web console, e.g. https://dns.example.com:53443 "
                                   "(the plugin adds /api)",
                    "x-ttywall": {"order": 1}},
            "stats_range": {"enum": ["LastHour", "LastDay", "LastWeek", "LastMonth"], "default": "LastHour",
                            "title": "Statistics period",
                            "description": "The period the query counts and the blocked share cover",
                            "x-ttywall": {"order": 2}},
            "protection_crit_after": {"type": "integer", "minimum": 60, "default": 3600,
                                      "title": "Disabled is critical after",
                                      "description": "Seconds blocking may stay disabled before it is critical "
                                                     "instead of a warning",
                                      "x-ttywall": {"order": 3, "unit": "s"}},
            "check_zones": {"type": "boolean", "default": True, "title": "Check zones",
                            "description": "Raise a problem for an expired zone or a failed zone transfer or notify",
                            "x-ttywall": {"order": 4}},
            "top_blocked": {"type": "boolean", "default": False, "title": "Show top blocked domain",
                            "description": "Off by default: domain names reveal what people browse",
                            "x-ttywall": {"order": 5, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": D.SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items() if k != "dns_down"},
                         "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._off = D.OffSince()

    async def _get(self, ctx: Context, path: str, **params: str) -> Mapping[str, Any]:
        """One GET; the answer's ``response`` object. The token travels in the query string (Technitium's API),
        so transport errors are re-raised without the URL."""
        token = ctx.secret("token", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        try:
            async with ctx.http().get(f"{base}{path}", params={**params, "token": token},
                                      headers={"Accept": "application/json"}) as r:
                if r.status in (401, 403):
                    raise AuthError(f"Technitium rejected the token (HTTP {r.status}); check the API token")
                if r.status != 200:
                    raise ConnectionError(f"Technitium answered HTTP {r.status} for {path}")
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise ValueError(f"Technitium answered non-JSON for {path}") from None
        except aiohttp.ClientError as e:
            raise ConnectionError(f"Technitium is not reachable ({type(e).__name__})") from None
        if not isinstance(body, dict):
            raise ValueError(f"unexpected answer from Technitium for {path}")
        status = body.get("status")
        if status in ("invalid-token", "2fa-required"):
            raise AuthError("Technitium rejected the token (" + str(status) + "); check the API token")
        if status == "error":
            msg = str(body.get("errorMessage") or "")[:80]
            if "denied" in msg.lower():
                raise AuthError(f"Technitium denied access for {path}; the token's user needs view permission")
            raise ValueError(f"Technitium reported an error for {path}")
        if status != "ok" or not isinstance(body.get("response"), dict):
            raise ValueError(f"unexpected answer from Technitium for {path}")
        return body["response"]

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        now = self._now()
        stats = await self._get(ctx, "/api/dashboard/stats/get", type=str(ctx.config.get("stats_range") or "LastHour"))
        settings = await self._get(ctx, "/api/settings/get")
        zones = await self._get(ctx, "/api/zones/list") if ctx.config.get("check_zones", True) else None
        try:
            return self._build(ctx, sev, now, stats, settings, zones)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Technitium ({type(e).__name__})") from None

    def _build(self, ctx: Context, sev: Mapping[str, str], now: float, stats: Mapping[str, Any],
               settings: Mapping[str, Any], zones: Mapping[str, Any] | None) -> Snapshot:
        st = stats["stats"]
        if not isinstance(st, dict) or "enableBlocking" not in settings:
            raise ValueError("fields missing")
        protection = bool(settings["enableBlocking"])
        off_since = self._off.track(ctx, now, protection)
        queries, blocked = D.num(st.get("totalQueries")), D.num(st.get("totalBlocked"))
        facts: dict[str, Any] = {
            "kind": "technitium", "running": True, "protection": protection, "queries": int(queries),
            "blocked": int(blocked), "blocked_pct": D.pct(blocked, queries),
            "clients": int(D.num(st.get("totalClients"))), "version": str(settings.get("version") or "")[:20]}
        if ctx.config.get("top_blocked"):
            top = stats.get("topBlockedDomains")
            if isinstance(top, list) and top and isinstance(top[0], dict) and top[0].get("name"):
                facts["top_blocked"] = str(top[0]["name"])[:60]
        back_in = None
        if not protection:
            till = parse_iso(settings.get("temporaryDisableBlockingTill")) if settings.get(
                "temporaryDisableBlockingTill") else None
            if till is not None and till.timestamp() > now:
                back_in = till.timestamp() - now
        items = D.protection_items("technitium", now, True, protection, off_since,
                                   float(ctx.config.get("protection_crit_after", 3600)), sev, back_in=back_in)
        if zones is not None:
            zitems, nzones = self._zone_items(sev, zones)
            facts["zones"], facts["zones_problem"] = nzones, len(zitems)
            items.extend(zitems)
        return Snapshot(items=tuple(items), facts=facts)

    @staticmethod
    def _zone_items(sev: Mapping[str, str], zones: Mapping[str, Any]) -> tuple[list[Item], int]:
        rows = zones["zones"]
        if not isinstance(rows, list):
            raise ValueError("zones list expected")
        out: list[Item] = []
        counted = 0
        for z in rows:
            # disabled zones and Technitium's built-in internal zones (localhost, reverse zones) are not checked
            if not isinstance(z, dict) or z.get("disabled") or z.get("internal"):
                continue
            counted += 1
            name = str(z["name"])[:80]
            if z.get("isExpired"):
                level, detail = sev["zone_expired"], "zone expired"
            elif z.get("syncFailed"):
                level, detail = sev["zone_sync_failed"], "zone transfer from the primary failed"
            elif z.get("notifyFailed"):
                level, detail = sev["zone_notify_failed"], "notify to a secondary failed"
            else:
                continue
            out.append(Item(f"zone:{name}", f"zone {name}", Severity.parse(level), detail,
                            labels={"kind": "technitium", "type": str(z.get("type") or "")[:20]}))
        out.sort(key=lambda i: (-int(i.severity), i.key))
        return out[:MAX_ZONE_ITEMS], counted

    async def test(self, ctx: Context) -> str:
        s = await self._get(ctx, "/api/settings/get")
        return f"connected; Technitium DNS {s.get('version', '?')}"


TechnitiumPlugin.widgets = D.widgets()
