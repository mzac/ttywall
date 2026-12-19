"""gatus plugin: Gatus endpoint health (docs/plugins/gatus.md). Read-only: only ``GET /api/v1/endpoints/statuses``."""

from __future__ import annotations

import fnmatch
import json
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._uptime as U
from ttywall.plugins._common import read_capped

SEVERITY_DEFAULTS = {"down": "crit"}
# Gatus pages the *results of each endpoint* (page 1 = the newest, oldest first within the page), not the list
# of endpoints: one request with pageSize=1 returns every endpoint with only its latest result.
STATUSES = "/api/v1/endpoints/statuses?page=1&pageSize=1"
MAX_BODY = 8 * 1024 * 1024


class GatusPlugin(Plugin):
    api = 1
    name = "gatus"
    title = "Gatus"
    category = "monitoring"
    summary = "Endpoint health from a Gatus status page."
    keywords = ('uptime', 'endpoints', 'status page')
    default_interval = 30.0
    secrets = {"token": "Bearer token, only when Gatus sits behind an authenticating proxy (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Gatus URL",
                    "description": "Base URL, e.g. https://status.example.com", "x-ttywall": {"order": 1}},
            "groups": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 50,
                       "title": "Groups",
                       "description": "Only endpoints of these groups (patterns with * allowed); empty: all",
                       "x-ttywall": {"order": 2}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What an unhealthy endpoint means here",
                         "properties": {"down": {"enum": U.SEV_CHOICES, "default": "crit", "title": "endpoint down"}},
                         "x-ttywall": {"order": 3, "advanced": True}},
        },
    }

    async def _get(self, ctx: Context, path: str) -> Any:
        headers = {"Accept": "application/json"}
        token = ctx.secret("token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"Gatus rejected the request (HTTP {r.status}); is a proxy asking for a token?")
            if r.status != 200:
                raise ConnectionError(f"Gatus answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Gatus answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError("Gatus answered non-JSON") from None

    async def _statuses(self, ctx: Context) -> list[Mapping[str, Any]]:
        body = await self._get(ctx, STATUSES)
        if not isinstance(body, list):
            raise ValueError("unexpected answer from Gatus")
        return [e for e in body if isinstance(e, dict)]

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        groups = [str(g) for g in ctx.config.get("groups") or []]
        mons = []
        try:
            for e in await self._statuses(ctx):
                group = str(e.get("group") or "")
                if groups and not any(fnmatch.fnmatchcase(group, g) for g in groups):
                    continue
                results = e.get("results")
                if not isinstance(results, list) or not results or not isinstance(results[-1], dict):
                    state, detail = "new", "no result yet"
                else:
                    last = results[-1]
                    ok = last.get("success")
                    if not isinstance(ok, bool):
                        raise ValueError("success missing")
                    errors = [str(x) for x in last.get("errors") or []][:1]
                    failed = [str(c.get("condition")) for c in last.get("conditionResults") or []
                              if isinstance(c, dict) and c.get("success") is False][:1]
                    state = "up" if ok else "down"
                    detail = "" if ok else (errors or failed or ["failing"])[0]
                    dur = last.get("duration")
                    if ok and isinstance(dur, (int, float)) and not isinstance(dur, bool):
                        detail = f"{dur / 1e6:g} ms"  # Gatus reports nanoseconds
                name = str(e.get("name") or e.get("key") or "?")
                mons.append({"name": f"{group}/{name}" if group else name, "state": state, "detail": detail})
        except (KeyError, TypeError, AttributeError) as err:
            raise ValueError(f"unexpected answer from Gatus ({type(err).__name__})") from None
        items, facts = U.monitor_items("gatus", mons, sev, 0)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = len(await self._statuses(ctx))
        return f"connected; {n} endpoint{'s' if n != 1 else ''}"


GatusPlugin.widgets = U.widgets()
