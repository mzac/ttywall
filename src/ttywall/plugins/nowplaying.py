"""nowplaying plugin: what is playing, from an MPD server or from media players of a ``homeassistant`` source
(docs/plugins/nowplaying.md, #824).

Read-only: to MPD only ``password``, ``status``, ``currentsong``, ``playlistinfo`` and ``idle`` can be sent
(``_mpd.line``); from Home Assistant only facts the other source already published are read. No cover art, no lyrics.
Tags are untrusted text: cleaned and cut. The history is memory only.
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._mpd as _mpd
from ttywall.plugins._common import sanitize
from ttywall.plugins._nowplaying import History, HistoryWidget, NowWidget, QueueWidget

PORT = 6600
HISTORY = 10
QUEUE = 3
SETTLE = 0.2                 # seconds after a change before the next read
TITLE_MAX, NAME_MAX = 200, 120
HA_EVERY = 2.0               # facts of the other source are in memory: asking them costs nothing
MISSING_AFTER = 60.0         # so long a player may be unknown at the start
HA_STATES = {"playing": "playing", "buffering": "playing", "paused": "paused", "off": "off", "standby": "off",
             "idle": "idle", "on": "idle"}


def clean(v: Any, limit: int = NAME_MAX) -> str:
    """A tag as one line of printable text, at most ``limit`` characters."""
    if not isinstance(v, str):
        return ""
    return " ".join(sanitize(v[:limit * 4]).split())[:limit].rstrip()


def _seconds(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and 0 <= n < 1e7 else None


def track(song: Mapping[str, str]) -> dict[str, Any]:
    """An MPD song. Without a title: the stream's name, else the file's name without folders and ending; never a URL."""
    title = clean(song.get("Title"), TITLE_MAX)
    if not title:
        path = song.get("file") or ""
        name = "" if "://" in path else path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        title = clean(song.get("Name") or name, TITLE_MAX) or "Unknown title"
    year = clean(song.get("Date"), 10)[:4]
    return {"title": title, "artist": clean(song.get("Artist") or song.get("AlbumArtist")),
            "album": clean(song.get("Album")), "year": year if year.isdigit() else "",
            "length": _seconds(song.get("duration") or song.get("Time"))}


class NowPlayingPlugin(Plugin):
    api = 1
    name = "nowplaying"
    title = "Now playing"
    category = "home"
    summary = "What is playing: an MPD server or Home Assistant media players, title and artist large."
    keywords = ("music", "song", "mpd", "media player", "radio", "cafe", "jukebox", "volumio", "mopidy")
    page_scenes = ("nowplaying",)
    default_interval = 15.0
    secrets = {"password": "MPD password (optional; a password with only the read permission is enough)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "mode": {"type": "string", "enum": ["mpd", "homeassistant"], "default": "mpd", "title": "Player",
                     "description": "mpd: ask an MPD server; homeassistant: media players of a homeassistant source",
                     "x-ttywall": {"order": 1}},
            "host": {"type": "string", "maxLength": 253, "pattern": r"^[^\s/@]*$", "title": "MPD host",
                     "description": "Host name or address of the MPD server, e.g. music.example.net",
                     "x-ttywall": {"order": 2}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": PORT, "title": "MPD port",
                     "x-ttywall": {"order": 3}},
            "source": {"type": "string", "pattern": r"^[A-Za-z0-9_-]*$", "title": "Home Assistant source",
                       "description": "Mode homeassistant: id of a homeassistant source of yours; the media players "
                                      "must be selected there (its entities option or display label)",
                       "x-ttywall": {"order": 4, "source_types": ["homeassistant"]}},
            "entities": {"type": "array", "maxItems": 8, "title": "Media players",
                         "items": {"type": "string", "pattern": r"^media_player\.[a-z0-9_]+$"},
                         "description": "Mode homeassistant: entity ids; the first that plays is shown",
                         "x-ttywall": {"order": 5}},
            "history": {"type": "integer", "minimum": 0, "maximum": 30, "default": HISTORY, "title": "Past titles",
                        "description": "How many earlier titles to keep (in memory only)", "x-ttywall": {"order": 6}},
            "idle_text": {"type": "string", "maxLength": 80, "title": "Text when nothing plays",
                          "x-ttywall": {"order": 7}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._history = History()
        self._started: float | None = None

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        if str(options.get("mode") or "mpd") == "mpd":
            return None if options.get("host") else (["host"], "name the MPD server")
        if not options.get("source"):
            return ["source"], "name the homeassistant source"
        return None if options.get("entities") else (["entities"], "name at least one media player")

    # ---- the facts
    def _snapshot(self, ctx: Context, *, mode: str, player: str, state: str, song: Mapping[str, Any] | None = None,
                  elapsed: float | None = None, queue: list[dict[str, Any]] | None = None) -> Snapshot:
        now = self._now()
        song = song or {}
        if state not in ("playing", "paused"):
            song, elapsed = {}, None
        title, artist, length = song.get("title", ""), song.get("artist", ""), song.get("length")
        self._history.update(now, state, title, artist, elapsed, length, max_gap=max(60.0, ctx.interval * 2 + 30))
        keep = ctx.config.get("history")
        playing = state == "playing"
        facts = {
            "mode": mode, "player": player, "state": state, "title": title, "artist": artist,
            "album": song.get("album", ""), "year": song.get("year", ""), "duration": length,
            # whole seconds, so that the same song gives the same facts from one read to the next
            "started": round(now - elapsed) if playing and elapsed is not None else None,
            "position": None if playing or elapsed is None else round(elapsed),
            "queue": queue or [], "history": self._history.earlier(HISTORY if keep is None else int(keep)),
            "spans": [dict(s) for s in self._history.spans],
            "idle_text": clean(ctx.config.get("idle_text"), 80),
            "summary": f"{title} ({artist})" if artist and title else title,
        }
        return Snapshot(facts=facts)

    # ---- MPD
    async def _connect(self, ctx: Context) -> _mpd.Client:
        host = str(ctx.config.get("host") or "")
        if not host:
            raise ValueError("no MPD host")
        client = _mpd.Client(host, int(ctx.config.get("port") or PORT), timeout=float(ctx.config.get("timeout") or 10))
        try:
            await client.connect(ctx.secret("password") or None)
        except _mpd.MpdAuthError as e:
            await client.close()
            raise AuthError(str(e)) from None
        except BaseException:
            await client.close()
            raise
        return client

    async def read_mpd(self, ctx: Context, client: _mpd.Client) -> Snapshot:
        try:
            status = dict(await client.command("status"))
            state = {"play": "playing", "pause": "paused", "stop": "stopped"}.get(status.get("state", ""))
            if state is None:
                raise _mpd.MpdError("MPD did not say its state")
            song, queue = None, []
            if state != "stopped":
                found = _mpd.songs(await client.command("currentsong"))
                song = track(found[0]) if found else None
            nxt, pos = status.get("nextsong", ""), status.get("song", "")
            if state != "stopped" and nxt.isdigit():
                # in random order only the next one is known; else the queue goes on from here
                if status.get("random") == "1" or not pos.isdigit() or int(nxt) != int(pos) + 1:
                    span = f"{int(nxt)}:{int(nxt) + 1}"
                else:
                    span = f"{int(nxt)}:{int(nxt) + QUEUE}"
                try:
                    rows = _mpd.songs(await client.command("playlistinfo", span))
                except _mpd.MpdRefused:            # the queue got shorter since ``status``
                    rows = []
                queue = [{k: t[k] for k in ("title", "artist", "length")} for t in map(track, rows)][:QUEUE]
        except _mpd.MpdAuthError as e:
            raise AuthError(str(e)) from None
        elapsed = _seconds(status.get("elapsed"))
        if song is not None and song["length"] is None:
            song["length"] = _seconds(status.get("duration"))
        return self._snapshot(ctx, mode="mpd", player="mpd", state=state, song=song, elapsed=elapsed, queue=queue)

    async def _run_mpd(self, ctx: Context) -> None:
        client: _mpd.Client | None = None
        try:
            while True:
                if client is None:
                    client = await self._connect(ctx)
                ctx.publish(await self.read_mpd(ctx, client))
                if not await client.idle(("player", "playlist", "options"), ctx.interval):
                    await client.close()       # no other command may follow an idle: a new connection
                    client = None
                else:
                    await asyncio.sleep(SETTLE)    # a seek or an edited queue is many changes: MPD keeps them for us
        finally:
            if client is not None:
                await client.close()

    # ---- Home Assistant
    def read_ha(self, ctx: Context) -> Snapshot | None:
        """The first media player that plays, else the first that is paused, else the first. None: the source
        publishes none of them."""
        src = str(ctx.config["source"])
        found: list[tuple[int, str, str]] = []
        for eid in ctx.config.get("entities") or []:
            raw = ctx.fact(src, f"entity/{eid}/state")
            if raw is None:
                continue
            state = "unavailable" if ctx.fact(src, f"entity/{eid}/avail", 1) == 0 else HA_STATES.get(str(raw), "idle")
            found.append(({"playing": 0, "paused": 1}.get(state, 2), eid, state))
        if not found:
            return None
        _, eid, state = min(found, key=lambda x: x[0])
        p = f"entity/{eid}/"

        def attr(name: str) -> Any:
            return ctx.fact(src, p + name)

        length = _seconds(attr("media_duration")) or None
        elapsed = _seconds(attr("media_position"))
        updated = attr("media_position_updated_at")
        if elapsed is not None and state == "playing" and updated:
            try:
                at = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
                if at.tzinfo is not None:
                    elapsed += max(0.0, self._now() - at.timestamp())
            except ValueError:
                pass
        if elapsed is not None and length is not None:
            elapsed = min(elapsed, length)
        title = clean(attr("media_title"), TITLE_MAX)
        artist = clean(attr("media_artist"))
        if state in ("playing", "paused") and not title:
            title = "Unknown title"
        song = {"title": title, "artist": artist, "album": clean(attr("media_album_name")), "year": "",
                "length": length}
        return self._snapshot(ctx, mode="homeassistant", player=clean(attr("name"), 60) or eid, state=state,
                              song=song, elapsed=elapsed)

    def ha_step(self, ctx: Context) -> None:
        src = str(ctx.config["source"])
        health = ctx.source_state(src)
        if self._started is None:
            self._started = self._now()
        waiting = self._now() - self._started < MISSING_AFTER
        if health is None:
            ctx.set_status("failed", f"there is no source {src!r}")
        elif not health.fresh:
            # the store keeps the last facts of a failed source: they must not pass as current (plugin API 1.13)
            if health.age is not None or not waiting:
                ctx.set_status("stale", f"source {src!r} is {health.state.replace('_', ' ')}")
        else:
            snap = self.read_ha(ctx)
            if snap is not None:
                ctx.publish(snap)
            elif not waiting:
                ctx.set_status("failed", f"source {src!r} publishes none of these media players (select them there)")

    async def run(self, ctx: Context) -> None:
        if str(ctx.config.get("mode") or "mpd") == "mpd":
            await self._run_mpd(ctx)
            return
        self._started = None
        while True:
            self.ha_step(ctx)
            await asyncio.sleep(min(ctx.interval, HA_EVERY))

    async def test(self, ctx: Context) -> str:
        if str(ctx.config.get("mode") or "mpd") != "mpd":
            health = ctx.source_state(str(ctx.config.get("source") or ""))
            if health is None:
                raise ValueError("there is no such source")
            snap = self.read_ha(ctx)
            if snap is None:
                raise ValueError("the source publishes none of these media players (select them there)")
            return f"{snap.facts['player']}: {snap.facts['state']}"
        client = await self._connect(ctx)
        try:
            snap = await self.read_mpd(ctx, client)
        finally:
            await client.close()
        return f"connected to MPD {client.version}; {snap.facts['state']}"


NowPlayingPlugin.widgets = {"now": NowWidget, "queue": QueueWidget, "history": HistoryWidget}
