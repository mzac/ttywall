"""adguard plugin: AdGuard Home protection state and query statistics (docs/plugins/adguard.md).

Read-only: only ``GET /control/status`` and ``GET /control/stats``. Never toggles protection.
"""

from __future__ import annotations

import base64
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._dnsblock as D

SEVERITY_DEFAULTS = {"protection_off": "warn", "protection_long": "crit", "dns_down": "crit"}


class AdGuardPlugin(Plugin):
    api = 1
    name = "adguard"
    title = "AdGuard Home"
    category = "dns"
    summary = "AdGuard Home protection, queries and blocked share."
    keywords = ('dns', 'ad blocker', 'filter')
    default_interval = 30.0
    secrets = {"password": "Password of the AdGuard Home user (AdGuard has no read-only role: use a dedicated user)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "AdGuard Home URL",
                    "description": "Base URL, e.g. https://adguard.example.com (the plugin adds /control)",
                    "x-ttywall": {"order": 1}},
            "username": {"type": "string", "title": "User name",
                         "description": "Leave empty when AdGuard Home has no authentication",
                         "x-ttywall": {"order": 2}},
            "protection_crit_after": {"type": "integer", "minimum": 60, "default": 3600,
                                      "title": "Disabled is critical after",
                                      "description": "Seconds blocking may stay disabled before it is critical "
                                                     "instead of a warning",
                                      "x-ttywall": {"order": 3, "unit": "s"}},
            "top_blocked": {"type": "boolean", "default": False, "title": "Show top blocked domain",
                            "description": "Off by default: domain names reveal what people browse",
                            "x-ttywall": {"order": 4, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": D.SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._off_since: float | None = None

    async def _get(self, ctx: Context, path: str) -> Mapping[str, Any]:
        headers = {"Accept": "application/json"}
        user = str(ctx.config.get("username") or "")
        if user:
            pw = ctx.secret("password", required=True) or ""
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/control{path}", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"AdGuard Home rejected the credentials (HTTP {r.status}); check the user name "
                                "and password")
            if r.status != 200:
                raise ConnectionError(f"AdGuard Home answered HTTP {r.status} for {path}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError(f"AdGuard Home answered non-JSON for {path}") from None
        if not isinstance(body, dict):
            raise ValueError(f"unexpected answer from AdGuard Home for {path}")
        return body

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        now = self._now()
        status = await self._get(ctx, "/status")
        stats = await self._get(ctx, "/stats")
        try:
            return self._build(ctx, sev, now, status, stats)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from AdGuard Home ({type(e).__name__})") from None

    def _build(self, ctx: Context, sev: Mapping[str, str], now: float, status: Mapping[str, Any],
               stats: Mapping[str, Any]) -> Snapshot:
        if "protection_enabled" not in status or "running" not in status:
            raise ValueError("status fields missing")
        protection, running = bool(status["protection_enabled"]), bool(status["running"])
        if protection:
            self._off_since = None
        elif self._off_since is None:
            self._off_since = now
        queries = D.num(stats.get("num_dns_queries", stats.get("dns_queries")))
        blocked = D.num(stats.get("num_blocked_filtering", stats.get("blocked_filtering")))
        facts: dict[str, Any] = {
            "kind": "adguard", "running": running, "protection": protection, "queries": int(queries),
            "blocked": int(blocked), "blocked_pct": D.pct(blocked, queries),
            "avg_ms": round(D.num(stats.get("avg_processing_time")) * 1000, 1),
            "version": str(status.get("version") or "")[:20]}
        if ctx.config.get("top_blocked"):
            top = stats.get("top_blocked_domains")
            if isinstance(top, list) and top and isinstance(top[0], dict) and top[0]:
                facts["top_blocked"] = str(next(iter(top[0])))[:60]
        # newer AdGuard Home versions report a timed pause in ms ("disable for 1 hour" in its interface)
        pause = status.get("protection_disabled_duration")
        back_in = D.num(pause) / 1000 if not protection and isinstance(pause, (int, float)) and pause > 0 else None
        items = D.protection_items("adguard", now, running, protection, self._off_since,
                                   float(ctx.config.get("protection_crit_after", 3600)), sev, back_in=back_in)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        s = await self._get(ctx, "/status")
        return f"connected; AdGuard Home {s.get('version', '?')}"


AdGuardPlugin.widgets = D.widgets()
