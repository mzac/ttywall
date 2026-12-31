"""example plugin: the template for a ttywall source plugin.

It polls a made-up service, "exampled", over HTTP:

    GET <url>/api/status        Authorization: Bearer <api_key>
    -> {"version": "1.4.2", "services": [{"name": "db", "state": "ok|degraded|down", "detail": "..."}]}

Copy this file, rename the class and ``name``, and change the three marked places: the options
(``config_schema``, ``secrets``), ``poll`` (what to ask and how to map it) and the widget.
Rules (full list in AGENTS.md and docs/plugins.md): import only from ``ttywall.plugin_api`` and the
standard library; network only through ``ctx.http()``; read only; secrets only through
``ctx.secret()``; raise on failure instead of publishing invented data.
A widget that also draws pixels (``PixelBox``), and any full-screen graphics page, follows
docs/design/style-guide.md.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import (AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)

# --- 1. what the instance may be configured with -------------------------------------------------------
# This schema is also the web form. Do not declare the common options (id, type, interval, verify, ca_file,
# fingerprint, timeout) or the secrets' api_key_file / api_key_env references: the runtime owns them and
# removes them before this schema is applied.
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "url": {"type": "string", "format": "uri", "title": "Service URL",
                "description": "Base URL of exampled, e.g. https://exampled.example.com",
                "x-ttywall": {"order": 1}},
        "severity": {
            "type": "object",
            "additionalProperties": False,
            "title": "Severity mapping",
            "description": "What each exampled state means here",
            "properties": {
                "degraded": {"enum": ["info", "warn", "crit"], "default": "warn", "title": "State 'degraded'"},
                "down": {"enum": ["info", "warn", "crit"], "default": "crit", "title": "State 'down'"},
            },
            "x-ttywall": {"order": 2, "advanced": True},
        },
    },
    "required": ["url"],
}

DEFAULT_SEVERITY = {"ok": "ok", "degraded": "warn", "down": "crit"}
GREY, GREEN, YELLOW, RED, WHITE = 7, 2, 3, 1, 15
SEV_COLOUR = {Severity.OK: GREEN, Severity.INFO: 6, Severity.WARN: YELLOW, Severity.CRIT: RED,
              Severity.UNKNOWN: GREY}


# --- 3. the widget: a pure function of the view; no I/O, no borders, from 40x8 up ----------------------
class ServicesWidget:
    """One row per service: state word, name, detail. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 6), (60, 12))  # characters: minimum and preferred size in the page editor

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = sorted(view.items, key=lambda i: (-int(i.severity), i.title))[: self.max]
        if not items:
            canvas.text(0, 0, "no data", GREY)
            return
        for y, it in enumerate(items[: canvas.h]):
            word = {Severity.OK: "OK", Severity.INFO: "INFO", Severity.WARN: "WARN", Severity.CRIT: "CRIT"}.get(
                it.severity, "?")  # words, never colour alone
            canvas.text(0, y, word.ljust(5), SEV_COLOUR.get(it.severity, GREY), bold=it.severity >= Severity.WARN)
            x = 6
            x += canvas.text_ellipsis(x, y, it.title, max(0, min(24, canvas.w - x)), WHITE)
            if it.detail and canvas.w - x > 8:
                canvas.text_ellipsis(x + 2, y, it.detail, canvas.w - x - 2, GREY)  # glyph fallbacks: caps.glyphs


class ExamplePlugin(Plugin):
    api = 1  # the major plugin API version this was written for
    name = "example"  # the type name used in settings
    title = "Example service"
    category = "generic"
    summary = "Services of an example HTTP API (the template to copy)."
    keywords = ("template", "example")
    config_schema = SCHEMA
    secrets = {"api_key": "API key of a read-only exampled user"}  # names and labels; never values
    default_interval = 30.0
    widgets = {"services": ServicesWidget}

    # --- 2. what to ask, and how the answer becomes items -----------------------------------------------
    async def poll(self, ctx: Context) -> Snapshot:
        key = ctx.secret("api_key", required=True)  # at call time: never cached across polls
        mapping = {**DEFAULT_SEVERITY, **(ctx.config.get("severity") or {})}
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}/api/status", headers={"Authorization": f"Bearer {key}"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"exampled rejected the API key (HTTP {r.status})")  # no value in the message
            if r.status != 200:
                raise ConnectionError(f"exampled answered HTTP {r.status}")
            body = await r.json(content_type=None)
        try:
            services = body["services"]
            items = tuple(
                Item(key=f"service/{s['name']}", title=str(s["name"]),
                     severity=Severity.parse(mapping[s["state"]]), detail=str(s.get("detail", ""))[:80],
                     labels={"kind": "service"})
                for s in services)
            version = str(body.get("version", ""))
        except (KeyError, TypeError) as e:  # a malformed answer is a failure, not an empty healthy wall
            raise ValueError(f"unexpected answer from exampled ({type(e).__name__})") from None
        # Optional: a short text for the core `strip` widget (one cell per source, docs/plugins.md), such as "8/8";
        # without it the cell shows the state and the open problem counts. Add it as facts["strip"].
        # Open data that asks to be named: also facts "credit", "licence" and "credit_required" (docs/plugins.md
        # section 4); ttywall prints them on boxes and pages.
        return Snapshot(items=items, facts={"version": version, "services": len(items)})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; exampled {snap.facts['version']}, {snap.facts['services']} services"
