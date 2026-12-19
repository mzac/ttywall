"""healthchecks plugin: Healthchecks (healthchecks.io or self-hosted) dead-man's-switch checks
(docs/plugins/healthchecks.md). Read-only: only ``GET /api/v3/checks/`` with a read-only API key."""

from __future__ import annotations

import json
import time
from urllib.parse import urlencode
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._uptime as U
from ttywall.plugins._common import fmt_age, read_capped

SEVERITY_DEFAULTS = {"down": "crit", "grace": "warn", "paused": "info", "new": "ok"}
STATES = {"up", "down", "grace", "paused", "new"}
MAX_BODY = 8 * 1024 * 1024


class HealthchecksPlugin(Plugin):
    api = 1
    name = "healthchecks"
    title = "Healthchecks"
    category = "monitoring"
    summary = "Cron and job check-ins from Healthchecks."
    keywords = ('cron', 'heartbeat', 'dead man')
    default_interval = 60.0
    secrets = {"api_key": "Read-only API key (project Settings, API Access, read-only key)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "default": "https://healthchecks.io", "title": "Healthchecks URL",
                    "description": "https://healthchecks.io, or your own instance", "x-ttywall": {"order": 1}},
            "tags": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 10, "title": "Tags",
                     "description": "Only checks with all of these tags; empty: every check of the project",
                     "x-ttywall": {"order": 2}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each state means here",
                         "properties": {k: {"enum": U.SEV_CHOICES, "default": d, "title": f"check {k}"}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 3, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    async def _checks(self, ctx: Context, tags: list[str] | None = None) -> list[Mapping[str, Any]]:
        key = ctx.secret("api_key", required=True) or ""
        base = str(ctx.config["url"]).rstrip("/")
        query = urlencode([("tag", t) for t in tags or []])
        async with ctx.http().get(f"{base}/api/v3/checks/" + (f"?{query}" if query else ""),
                                  headers={"X-Api-Key": key, "Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Healthchecks rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Healthchecks answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Healthchecks answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Healthchecks answered non-JSON") from None
        checks = body.get("checks") if isinstance(body, dict) else None
        if not isinstance(checks, list):
            raise ValueError("unexpected answer from Healthchecks")
        return [c for c in checks if isinstance(c, dict)]

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        now = self._now()
        mons = []
        for c in await self._checks(ctx, [str(t) for t in ctx.config.get("tags") or []]):
            state = c.get("status")
            if state not in STATES:
                raise ValueError("unexpected check status")
            name = str(c.get("name") or c.get("slug") or c.get("uuid") or "?")
            last = c.get("last_ping")
            detail = ""
            if state in ("down", "grace"):
                detail = "never pinged" if not last else f"last ping {fmt_age(now - _ts(last, now))} ago"
            elif state == "paused":
                detail = "paused"
            elif state == "new":
                detail = "no ping yet"
            mons.append({"name": name, "state": state, "detail": detail})
        items, facts = U.monitor_items("healthchecks", mons, sev, now)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        n = len(await self._checks(ctx))
        return f"connected; {n} check{'s' if n != 1 else ''}"


def _ts(text: Any, default: float) -> float:
    """An ISO 8601 time (``2026-01-01T10:00:00+00:00``) as epoch seconds; ``default`` when it is not one."""
    import datetime

    try:
        return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return default


HealthchecksPlugin.widgets = U.widgets()
