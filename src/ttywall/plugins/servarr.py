"""servarr: health checks of the Sonarr / Radarr / Lidarr / Readarr / Prowlarr family.

Two read-only GETs per poll, both with the ``X-Api-Key`` header:

    GET <url><api>/system/status  -> {"appName": "Sonarr", "version": "4.0.1.929", ...}
    GET <url><api>/health         -> [{"source": "IndexerStatusCheck", "type": "ok|notice|warning|error",
                                       "message": "..."}]

``<api>`` is ``/api/v3`` for Sonarr and Radarr and ``/api/v1`` for Lidarr, Readarr and Prowlarr.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import (AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)

APPS = {"sonarr": "/api/v3", "radarr": "/api/v3", "lidarr": "/api/v1", "readarr": "/api/v1",
        "prowlarr": "/api/v1"}
# what each health "type" means here; the user can override it with the `severity` option
DEFAULT_SEVERITY = {"ok": "ok", "notice": "info", "warning": "warn", "error": "crit"}
LEVELS = ["info", "warn", "crit"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "url": {"type": "string", "format": "uri", "title": "Application URL",
                "description": "Base URL including any URL base, e.g. https://sonarr.example.com",
                "x-ttywall": {"order": 1}},
        "app": {"enum": sorted(APPS), "default": "sonarr", "title": "Application",
                "description": "Which application this is (selects the API version path)",
                "x-ttywall": {"order": 2}},
        "severity": {
            "type": "object",
            "additionalProperties": False,
            "title": "Severity mapping",
            "description": "What each health check type means here",
            "properties": {
                "notice": {"enum": LEVELS, "default": "info", "title": "Type 'notice'"},
                "warning": {"enum": LEVELS, "default": "warn", "title": "Type 'warning'"},
                "error": {"enum": LEVELS, "default": "crit", "title": "Type 'error'"},
            },
            "x-ttywall": {"order": 3, "advanced": True},
        },
    },
    "required": ["url"],
}

GREY, GREEN, YELLOW, RED, WHITE, CYAN = 7, 2, 3, 1, 15, 6
SEV_COLOUR = {Severity.OK: GREEN, Severity.INFO: CYAN, Severity.WARN: YELLOW, Severity.CRIT: RED,
              Severity.UNKNOWN: GREY}
WORDS = {Severity.OK: "OK", Severity.INFO: "INFO", Severity.WARN: "WARN", Severity.CRIT: "CRIT"}


class HealthWidget:
    """One row per health check, worst first: severity word, check name, message. Option: ``max`` (rows)."""

    size_hints = SizeHints((32, 6), (70, 12))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if canvas.w <= 0 or canvas.h <= 0:
            return
        items = sorted(view.items, key=lambda i: (-int(i.severity), i.title))[: self.max]
        if not items:
            if "version" in view.facts:  # polled, and the application reports no failing check
                canvas.text_ellipsis(0, 0, f"OK    all checks pass (version {view.facts['version']})", canvas.w, GREEN)
            else:
                canvas.text(0, 0, "no data", GREY)
            return
        # one column for the check names, so the messages line up
        tw = max(0, min(24, max(len(i.title) for i in items), canvas.w - 6))
        for y, it in enumerate(items[: canvas.h]):
            canvas.text(0, y, WORDS.get(it.severity, "?").ljust(5), SEV_COLOUR.get(it.severity, GREY),
                        bold=it.severity >= Severity.WARN)
            canvas.text_ellipsis(6, y, it.title, tw, WHITE)
            x = 6 + tw + 2
            if it.detail and canvas.w - x > 8:
                canvas.text_ellipsis(x, y, it.detail, canvas.w - x, GREY)


class ServarrPlugin(Plugin):
    api = 1
    name = "servarr"
    title = "Sonarr / Radarr / Prowlarr"
    category = "media"
    summary = "Health checks of Sonarr, Radarr, Lidarr, Readarr and Prowlarr."
    keywords = ("arr", "sonarr", "radarr", "lidarr", "readarr", "prowlarr", "media")
    config_schema = SCHEMA
    secrets = {"api_key": "API key of the application (Settings > General)"}
    default_interval = 60.0
    widgets = {"health": HealthWidget}

    async def _get(self, ctx: Context, url: str, key: str) -> Any:
        async with ctx.http().get(url, headers={"X-Api-Key": key}) as r:
            if r.status in (401, 403):
                raise AuthError(f"the application rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"the application answered HTTP {r.status}")
            return await r.json(content_type=None)

    async def poll(self, ctx: Context) -> Snapshot:
        key = ctx.secret("api_key", required=True)
        app = str(ctx.config.get("app") or "sonarr")
        mapping = {**DEFAULT_SEVERITY, **(ctx.config.get("severity") or {})}
        base = str(ctx.config["url"]).rstrip("/") + APPS.get(app, "/api/v3")
        status = await self._get(ctx, f"{base}/system/status", key)
        health = await self._get(ctx, f"{base}/health", key)
        try:
            version = str(status["version"])
            seen: dict[str, int] = {}
            items = []
            for h in health:
                src = str(h["source"])
                n = seen[src] = seen.get(src, 0) + 1  # one source can report several messages
                kind = str(h["type"]).lower()
                # a type a newer release adds is shown as a warning rather than failing the whole source
                sev = Severity.parse(mapping[kind]) if kind in mapping else Severity.WARN
                items.append(Item(key=f"health/{src}" + (f"/{n}" if n > 1 else ""), title=src,
                                  severity=sev, detail=str(h.get("message", ""))[:80],
                                  labels={"kind": "health", "app": app}))
        except (KeyError, TypeError) as e:
            raise ValueError(f"unexpected answer from the application ({type(e).__name__})") from None
        issues = sum(1 for i in items if i.severity >= Severity.WARN)
        return Snapshot(items=tuple(items), facts={"version": version, "checks": len(items), "issues": issues,
                                                   "strip": f"{issues} issues" if issues else "ok"})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; version {snap.facts['version']}, {snap.facts['issues']} issues"
