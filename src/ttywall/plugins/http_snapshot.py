"""http_snapshot plugin: GET an endpoint that answers one snapshot as JSON (docs/plugins/http_snapshot.md,
docs/snapshot.schema.json). The route for other languages and for services of your own. Read-only: only ``GET``."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
from ttywall.plugins._common import read_capped
from ttywall.plugins._snapshot import MAX_LINE, WIDGETS, parse_snapshot

HEADER_RE = r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$"  # an HTTP token (RFC 9110)


class HttpSnapshotPlugin(Plugin):
    api = 1
    name = "http_snapshot"
    title = "HTTP snapshot"
    category = "generic"
    summary = "An endpoint of your own that answers ttywall's snapshot JSON."
    keywords = ("custom", "json", "external", "api", "script")
    default_interval = 30.0
    secrets = {"token": "Token for bearer authentication, or the value of the custom header (optional)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "URL",
                    "description": "The endpoint; one GET per poll, answering a snapshot (docs/snapshot.schema.json)",
                    "x-ttywall": {"order": 1}},
            "auth": {"enum": ["none", "bearer", "header"], "default": "none", "title": "Authentication",
                     "description": "bearer: Authorization: Bearer <token>; header: <header name>: <token>",
                     "x-ttywall": {"order": 2}},
            "header_name": {"type": "string", "pattern": HEADER_RE, "title": "Header name",
                            "description": "For auth 'header' (X-Api-Key); the secret 'token' is its value",
                            "x-ttywall": {"order": 3}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if options.get("auth") == "header" and not options.get("header_name"):
            return (["header_name"], "auth 'header' needs the header name")
        return None

    async def _fetch(self, ctx: Context) -> Any:
        mode = ctx.config.get("auth", "none")
        headers = {"Accept": "application/json"}
        if mode == "bearer":
            headers["Authorization"] = f"Bearer {ctx.secret('token', required=True)}"
        elif mode == "header":
            name = str(ctx.config.get("header_name") or "")
            if not re.match(HEADER_RE, name):
                raise ValueError("auth 'header' needs a valid header name")
            headers[name] = ctx.secret("token", required=True) or ""
        # with credentials, redirects are not followed: the header would travel to wherever it points
        async with ctx.http().get(str(ctx.config["url"]), headers=headers, allow_redirects=mode == "none") as r:
            if r.status in (401, 403):
                raise AuthError(f"the endpoint rejected the credentials (HTTP {r.status})")
            if 300 <= r.status < 400:
                raise ConnectionError(f"the endpoint redirects (HTTP {r.status}); with authentication give the final URL")
            if r.status != 200:
                raise ConnectionError(f"the endpoint answered HTTP {r.status}")
            raw = await read_capped(r, MAX_LINE, "the answer")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError("the endpoint answered non-JSON (or nested too deeply)") from None

    async def poll(self, ctx: Context) -> Snapshot:
        return parse_snapshot(await self._fetch(ctx))

    async def test(self, ctx: Context) -> str:
        snap = parse_snapshot(await self._fetch(ctx))
        n = len(snap.items)
        return f"connected; a valid snapshot with {n} item{'s' if n != 1 else ''}"


HttpSnapshotPlugin.widgets = dict(WIDGETS)
