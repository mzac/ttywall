"""plex: sessions and server version of a Plex Media Server, read-only.

    GET <url>/identity         -> {"MediaContainer": {"version": "1.41.3.9314-a0bfb8370"}}   (no token needed)
    GET <url>/status/sessions  -> {"MediaContainer": {"size": 1, "Metadata": [{"title", "grandparentTitle",
                                   "User": {"title"}, "Player": {"title", "state"}, "Session": {"id"},
                                   "TranscodeSession": {...}}]}}

The token goes in the ``X-Plex-Token`` header; answers are requested as JSON.
"""

from __future__ import annotations

from typing import Any

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot

from ._media import Session, SessionsWidget, build, clean, common_properties

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": common_properties("https://plex.example.com:32400"), "required": ["url"]}


class PlexPlugin(Plugin):
    api = 1
    name = "plex"
    title = "Plex"
    category = "media"
    summary = "Who is streaming from a Plex Media Server, and how many transcodes."
    keywords = ("plex", "media", "streams", "sessions")
    config_schema = SCHEMA
    secrets = {"token": "Plex token (X-Plex-Token) of the server owner"}
    default_interval = 30.0
    widgets = {"sessions": SessionsWidget}

    async def _get(self, ctx: Context, url: str, token: str) -> Any:
        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        async with ctx.http().get(url, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"the server rejected the token (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"the server answered HTTP {r.status}")
            return await r.json(content_type=None)

    async def poll(self, ctx: Context) -> Snapshot:
        token = ctx.secret("token", required=True)
        base = str(ctx.config["url"]).rstrip("/")
        # the sessions list first: /identity is open, so it cannot tell a wrong token
        raw = await self._get(ctx, f"{base}/status/sessions", token)
        ident = await self._get(ctx, f"{base}/identity", token)
        try:
            version = str(ident["MediaContainer"]["version"])
            sessions = []
            for m in raw["MediaContainer"].get("Metadata") or []:
                title, show = clean(m.get("title")), clean(m.get("grandparentTitle"))
                player = m.get("Player") or {}
                sessions.append(Session(
                    sid=clean((m.get("Session") or {}).get("id") or m["sessionKey"], 64),
                    user=clean((m.get("User") or {}).get("title"), 32),
                    title=f"{show}: {title}" if show and title else (title or show),
                    device=clean(player.get("title") or player.get("product"), 32),
                    client=clean(player.get("product"), 32),
                    paused=str(player.get("state")) == "paused",
                    transcoding=any(str((m.get("TranscodeSession") or {}).get(k)) == "transcode"
                                    for k in ("videoDecision", "audioDecision"))))
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"unexpected answer from the server ({type(e).__name__})") from None
        items, facts = build(sessions, ctx.config, "plex")
        return Snapshot(items=items, facts={**facts, "version": version})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; version {snap.facts['version']}, {snap.facts['streams']} streams"
