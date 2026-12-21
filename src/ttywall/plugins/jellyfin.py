"""jellyfin: sessions and server version of a Jellyfin (or Emby) server, read-only.

    GET <url>/System/Info  -> {"ServerName": "...", "Version": "10.9.0"}
    GET <url>/Sessions     -> [{"Id", "UserName", "DeviceName", "NowPlayingItem": {...}, "PlayState": {"IsPaused"},
                                "TranscodingInfo": {...}}]

Both with the ``X-Emby-Token`` header (an API key from Dashboard > API Keys).
"""

from __future__ import annotations

from typing import Any

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot

from ._media import Session, SessionsWidget, build, clean, common_properties

SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": common_properties("https://jellyfin.example.com"), "required": ["url"]}


def title_of(now: dict[str, Any]) -> str:
    name = clean(now.get("Name"))
    series = clean(now.get("SeriesName"))
    return f"{series}: {name}" if series and name else (name or series)


class JellyfinPlugin(Plugin):
    api = 1
    name = "jellyfin"
    title = "Jellyfin"
    category = "media"
    summary = "Who is streaming from a Jellyfin or Emby server, and how many transcodes."
    keywords = ("jellyfin", "emby", "media", "streams", "sessions")
    config_schema = SCHEMA
    secrets = {"api_key": "API key (Dashboard > API Keys)"}
    default_interval = 30.0
    widgets = {"sessions": SessionsWidget}

    async def _get(self, ctx: Context, url: str, key: str) -> Any:
        async with ctx.http().get(url, headers={"X-Emby-Token": key}) as r:
            if r.status in (401, 403):
                raise AuthError(f"the server rejected the API key (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"the server answered HTTP {r.status}")
            return await r.json(content_type=None)

    async def poll(self, ctx: Context) -> Snapshot:
        key = ctx.secret("api_key", required=True)
        base = str(ctx.config["url"]).rstrip("/")
        info = await self._get(ctx, f"{base}/System/Info", key)
        raw = await self._get(ctx, f"{base}/Sessions", key)
        try:
            version = str(info["Version"])
            sessions = []
            for s in raw:
                now = s.get("NowPlayingItem")
                if not now:  # a connected client that plays nothing
                    continue
                sessions.append(Session(
                    sid=clean(s["Id"], 64), user=clean(s.get("UserName"), 32), title=title_of(now),
                    device=clean(s.get("DeviceName") or s.get("Client"), 32), client=clean(s.get("Client"), 32),
                    paused=bool((s.get("PlayState") or {}).get("IsPaused")),
                    transcoding=bool(s.get("TranscodingInfo")
                                     and not (s["TranscodingInfo"].get("IsVideoDirect")
                                              and s["TranscodingInfo"].get("IsAudioDirect")))))
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"unexpected answer from the server ({type(e).__name__})") from None
        items, facts = build(sessions, ctx.config, "jellyfin")
        return Snapshot(items=items, facts={**facts, "version": version})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; version {snap.facts['version']}, {snap.facts['streams']} streams"
