"""pihole plugin: Pi-hole v6 (and, optionally, v5) blocking state and statistics (docs/plugins/pihole.md).

v6: one session (``POST /api/auth`` with the application password, sid in ``X-FTL-SID``) is reused for every poll,
renewed once on a 401 and closed with ``DELETE /api/auth`` when the plugin stops: Pi-hole limits concurrent
sessions. Those two requests change nothing about the Pi-hole configuration. Everything else is ``GET``.
v5: ``GET /admin/api.php?summaryRaw`` (the API key, when given, goes in the query as Pi-hole v5 requires).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._dnsblock as D
from ttywall.plugins._common import fmt_age

SEVERITY_DEFAULTS = {"protection_off": "warn", "protection_long": "crit", "dns_down": "crit", "gravity_old": "warn"}


class PiholePlugin(Plugin):
    api = 1
    name = "pihole"
    title = "Pi-hole"
    category = "dns"
    summary = "Pi-hole status, queries and blocked share."
    keywords = ('dns', 'ad blocker', 'filter')
    default_interval = 30.0
    secrets = {"password": "Application password (v6) or API key (v5) of Pi-hole; empty when Pi-hole has none"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Pi-hole URL",
                    "description": "Base URL, e.g. https://pihole.example.com", "x-ttywall": {"order": 1}},
            "api_version": {"enum": ["6", "5"], "default": "6", "title": "API version",
                            "description": "6 for Pi-hole v6 (session login), 5 for the old /admin/api.php",
                            "x-ttywall": {"order": 2}},
            "protection_crit_after": {"type": "integer", "minimum": 60, "default": 3600,
                                      "title": "Disabled is critical after",
                                      "description": "Seconds blocking may stay disabled before it is critical "
                                                     "instead of a warning",
                                      "x-ttywall": {"order": 3, "unit": "s"}},
            "gravity_max_age_days": {"type": "integer", "minimum": 1, "default": 14, "title": "Gravity older than",
                                     "description": "Days since the gravity list was updated before it is a problem",
                                     "x-ttywall": {"order": 4, "unit": "d"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": D.SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._sid: str | None = None
        self._off_since: float | None = None
        self._logged_in = False

    # -- v6 session --
    def _base(self, ctx: Context) -> str:
        return str(ctx.config["url"]).rstrip("/")

    async def _login(self, ctx: Context) -> None:
        pw = ctx.secret("password") or ""
        async with ctx.http().request("POST", f"{self._base(ctx)}/api/auth", json={"password": pw},
                                      headers={"Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Pi-hole rejected the password (HTTP {r.status}); check the application password")
            if r.status != 200:
                raise ConnectionError(f"Pi-hole answered HTTP {r.status} for the login")
            try:
                body = await r.json(content_type=None)
                sess = body["session"]
            except (ValueError, KeyError, TypeError):
                raise ValueError("unexpected answer from Pi-hole for the login") from None
        if not isinstance(sess, dict) or not sess.get("valid"):
            raise AuthError("Pi-hole did not accept the password (no valid session)")
        sid = sess.get("sid")
        self._sid = str(sid) if sid else None  # no password set: the API is open and there is no sid
        self._logged_in = True

    async def _get6(self, ctx: Context, path: str, retry: bool = True) -> Mapping[str, Any]:
        if not self._logged_in:
            await self._login(ctx)
        headers = {"Accept": "application/json"}
        if self._sid:
            headers["X-FTL-SID"] = self._sid
        async with ctx.http().get(f"{self._base(ctx)}{path}", headers=headers) as r:
            status = r.status
            if status == 200:
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise ValueError(f"Pi-hole answered non-JSON for {path}") from None
        if status == 401 and retry:  # the session expired or was dropped: log in once more
            self._logged_in, self._sid = False, None
            return await self._get6(ctx, path, retry=False)
        if status in (401, 403):
            raise AuthError(f"Pi-hole rejected the session (HTTP {status}); check the application password")
        if status != 200:
            raise ConnectionError(f"Pi-hole answered HTTP {status} for {path}")
        if not isinstance(body, dict):
            raise ValueError(f"unexpected answer from Pi-hole for {path}")
        return body

    async def _logout(self, ctx: Context) -> None:
        if not (self._logged_in and self._sid):
            return
        sid, self._sid, self._logged_in = self._sid, None, False
        try:
            async with ctx.http().request("DELETE", f"{self._base(ctx)}/api/auth", headers={"X-FTL-SID": sid}):
                pass
        except Exception:  # noqa: BLE001  best effort: the session also expires on its own
            pass

    async def run(self, ctx: Context) -> None:
        try:
            await super().run(ctx)
        finally:
            if self._logged_in:
                await asyncio.shield(self._logout(ctx))

    # -- polling --
    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        now = self._now()
        if str(ctx.config.get("api_version", "6")) == "5":
            raw = await self._get5(ctx)
            build: Callable[[], Snapshot] = lambda: self._build5(ctx, sev, now, raw)
        else:
            summary = await self._get6(ctx, "/api/stats/summary")
            blocking = await self._get6(ctx, "/api/dns/blocking")
            build = lambda: self._build6(ctx, sev, now, summary, blocking)
        try:
            return build()
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Pi-hole ({type(e).__name__})") from None

    def _track(self, now: float, protection: bool) -> None:
        if protection:
            self._off_since = None
        elif self._off_since is None:
            self._off_since = now

    def _finish(self, ctx: Context, sev: Mapping[str, str], now: float, running: bool, protection: bool,
                facts: dict[str, Any], back_in: float | None = None) -> Snapshot:
        self._track(now, protection)
        facts.update({"kind": "pihole", "running": running, "protection": protection})
        items = D.protection_items("pihole", now, running, protection, self._off_since,
                                   float(ctx.config.get("protection_crit_after", 3600)), sev,
                                   down_detail="blocking failed: FTL is not filtering", back_in=back_in)
        age = facts.get("gravity_age")
        if age is not None:
            limit = float(ctx.config.get("gravity_max_age_days", 14)) * 86400
            old = age > limit
            items.append(Item("gravity", "gravity list", Severity.parse(sev["gravity_old"]) if old else Severity.OK,
                              f"updated {fmt_age(age)} ago", since=now - age if old else None,
                              labels={"kind": "pihole"}))
        return Snapshot(items=tuple(items), facts=facts)

    def _build6(self, ctx: Context, sev: Mapping[str, str], now: float, summary: Mapping[str, Any],
                blocking: Mapping[str, Any]) -> Snapshot:
        q, cl, gr = summary["queries"], summary["clients"], summary["gravity"]
        queries, blocked = D.num(q["total"]), D.num(q["blocked"])
        state = str(blocking["blocking"]).lower()
        facts: dict[str, Any] = {
            "queries": int(queries), "blocked": int(blocked),
            "blocked_pct": round(D.num(q.get("percent_blocked", D.pct(blocked, queries))), 1),
            "clients": int(D.num(cl.get("active"))), "gravity_domains": int(D.num(gr.get("domains_being_blocked")))}
        updated = D.num(gr.get("last_update"))
        if updated > 0:
            facts["gravity_age"] = max(0.0, now - updated)
        # "failed" = blocking could not be switched on (FTL running but not filtering); "unknown" = no answer yet
        running = state != "failed"
        timer = blocking.get("timer")  # seconds until a timed "disable" ends, null when not timed
        back_in = float(timer) if isinstance(timer, (int, float)) and not isinstance(timer, bool) and timer > 0 \
            else None
        return self._finish(ctx, sev, now, running, state == "enabled", facts,
                            back_in=back_in if state == "disabled" else None)

    async def _get5(self, ctx: Context) -> Mapping[str, Any]:
        key = ctx.secret("password")
        params = {"summaryRaw": "", **({"auth": key} if key else {})}
        try:
            async with ctx.http().get(f"{self._base(ctx)}/admin/api.php", params=params) as r:
                if r.status in (401, 403):
                    raise AuthError(f"Pi-hole rejected the API key (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"Pi-hole answered HTTP {r.status} for the summary")
                body = await r.json(content_type=None)
        except (AuthError, ConnectionError):
            raise
        except ValueError:
            raise ValueError("Pi-hole answered non-JSON for the summary") from None
        except Exception as e:  # noqa: BLE001  aiohttp errors quote the URL, which carries the key
            raise ConnectionError(f"cannot read Pi-hole ({type(e).__name__})") from None
        if body == []:  # v5 answers an empty list when the summary needs an API key it did not get
            raise AuthError("Pi-hole wants an API key (empty answer); set the password to the v5 API key")
        if not isinstance(body, dict) or "status" not in body:
            raise ValueError("unexpected answer from Pi-hole for the summary")
        return body

    def _build5(self, ctx: Context, sev: Mapping[str, str], now: float, raw: Mapping[str, Any]) -> Snapshot:
        queries, blocked = D.num(raw["dns_queries_today"]), D.num(raw["ads_blocked_today"])
        facts: dict[str, Any] = {
            "queries": int(queries), "blocked": int(blocked),
            "blocked_pct": round(D.num(raw.get("ads_percentage_today", D.pct(blocked, queries))), 1),
            "clients": int(D.num(raw.get("unique_clients"))),
            "gravity_domains": int(D.num(raw.get("domains_being_blocked")))}
        grav = raw.get("gravity_last_updated")
        updated = D.num(grav.get("absolute")) if isinstance(grav, dict) else 0.0
        if updated > 0:
            facts["gravity_age"] = max(0.0, now - updated)
        return self._finish(ctx, sev, now, True, str(raw["status"]).lower() == "enabled", facts)

    async def test(self, ctx: Context) -> str:
        if str(ctx.config.get("api_version", "6")) == "5":
            await self._get5(ctx)
            return "connected; Pi-hole v5 API"
        try:
            body = await self._get6(ctx, "/api/info/ftl")
            ftl = body.get("ftl") or {}
            return f"connected; Pi-hole FTL {ftl.get('version', '?')}" if isinstance(ftl, dict) else "connected"
        finally:
            await self._logout(ctx)  # a Test must not leave a session behind


PiholePlugin.widgets = D.widgets()
