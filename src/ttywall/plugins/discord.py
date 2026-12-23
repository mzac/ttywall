"""discord plugin: recent messages of chosen channels (docs/plugins/discord.md). Read-only: ``GET`` requests to
``/channels/<id>`` and ``/channels/<id>/messages`` only, checked before every request, with a bot token (never a
user token). With ``live`` the gateway is used too: identify (as invisible, message events only) and heartbeat are
the only frames ever sent, and no privileged intent is needed."""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime
from typing import Any, AsyncIterator

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._chat import (TEXT_MAX, WIDGETS, ChatPlugin, Msg, common_schema, live_schema, person, socket_json,
                                   socket_url)
from ttywall.plugins._common import read_capped
from ttywall.plugins._tickets import clean

DEFAULT_URL = "https://discord.com/api/v10"
MAX_BODY = 4 * 1024 * 1024
CHANNEL = r"\d{1,25}"
ALLOWED = (re.compile(rf"/channels/{CHANNEL}"), re.compile(rf"/channels/{CHANNEL}/messages"),
           re.compile(r"/gateway"))
DIRECT_TYPES = (1, 3)
# text, voice (its text chat), announcement, threads, stage
TEXT_TYPES = (0, 2, 5, 10, 11, 12, 13)
# default, reply, slash command, context menu command: what a person or bot wrote
MESSAGE_TYPES = (0, 19, 20, 23)


HEARTBEAT, IDENTIFY = 1, 2
SENT_OPS = (HEARTBEAT, IDENTIFY)  # everything the gateway is ever sent
INTENT_GUILD_MESSAGES = 1 << 9    # that a message exists; its content is fetched by GET


async def _send(ws: Any, op: int, data: Any) -> None:
    if op not in SENT_OPS:  # read-only
        raise RuntimeError("gateway operation outside the read-only allow-list")
    await ws.send_json({"op": op, "d": data})


def _name(user: Any) -> str:
    u = user if isinstance(user, dict) else {}
    return str(u.get("global_name") or u.get("username") or "")


def discord_text(text: str, users: dict[str, str], names: str = "full") -> str:
    """Discord markup to plain text: ``<@id>`` becomes ``@name`` under the ``names`` privacy mode."""
    def user(m: re.Match[str]) -> str:
        if names == "hidden":
            return "@someone"
        name = users.get(m.group(1), "")
        return "@" + (person(name, names) or "someone")

    out = re.sub(r"<@!?(\d{1,25})>", user, text)
    out = re.sub(r"<@&\d{1,25}>", "@role", out)
    out = re.sub(r"<#\d{1,25}>", "#channel", out)
    out = re.sub(r"<a?:(\w{1,32}):\d{1,25}>", r":\1:", out)
    return re.sub(r"<t:\d{1,12}(:[a-zA-Z])?>", "[time]", out)


def _embed_text(embeds: Any) -> str:
    """The first embed's title and description, for messages with no text of their own (alert webhooks)."""
    for e in embeds[:5] if isinstance(embeds, list) else ():
        if isinstance(e, dict):
            t = " ".join(str(e.get(k) or "") for k in ("title", "description")).strip()
            if t:
                return t
    return ""


class DiscordPlugin(ChatPlugin):
    name = "discord"
    title = "Discord"
    summary = "Recent messages and mentions of chosen Discord channels (read-only bot)."
    keywords = ("chat", "messages", "channel", "bot", "guild")
    channel_id = re.compile(CHANNEL)
    live_backoff = (90.0, 900.0)  # Discord allows 1000 identifies a day
    secrets = {"token": "Discord bot token (never a user token) of a bot that can only view and read the channels"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "API URL",
                    "description": "https://discord.com/api/v10 (change only for a proxy)",
                    "x-ttywall": {"order": 1, "advanced": True}},
            **common_schema(2, CHANNEL, "channel id (a number)"),
            "live": live_schema(10, True, "Use the gateway so new messages show at once (the bot stays invisible). "
                                         "Polling continues either way"),
        },
        "required": ["channels"],
    }
    widgets = dict(WIDGETS)

    def __init__(self) -> None:
        super().__init__()
        self._titles: dict[str, str] = {}

    async def _get(self, ctx: Context, path: str, params: dict[str, str] | None = None) -> Any:
        if not any(p.fullmatch(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no bot token set")
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params, allow_redirects=False,  # never off the allow-list
                                  headers={"Authorization": f"Bot {token}",
                                           "User-Agent": "DiscordBot (ttywall, 1.0)"}) as r:
            if r.status == 401:
                raise AuthError("Discord refused the bot token (HTTP 401)")
            if r.status == 429:
                raise ConnectionError(f"Discord rate limited the request (retry after "
                                      f"{clean(r.headers.get('Retry-After', ''), 6)} s)")
            if r.status in (403, 404):  # missing permission, no such channel: a setup error
                raise ValueError(f"Discord refused the request (HTTP {r.status}; can the bot view the channel "
                                 f"and read its history?)")
            if r.status != 200:
                raise ConnectionError(f"Discord answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Discord answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError("Discord answered non-JSON") from None

    def live_enabled(self, ctx: Context) -> bool:
        return bool(ctx.config.get("live", True))

    async def live_events(self, ctx: Context) -> AsyncIterator[str | None]:
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        answer = await self._get(ctx, "/gateway")
        url = socket_url(answer.get("url") if isinstance(answer, dict) else None, base,
                         ".discord.gg" if base == DEFAULT_URL else "")  # the token is sent there
        ws = await ctx.http().ws_connect(url.rstrip("/") + "/?v=10&encoding=json", max_msg_size=1024 * 1024)
        beat: asyncio.Task | None = None
        state: dict[str, Any] = {"seq": None, "acked": True}

        async def heartbeat(every: float) -> None:
            await asyncio.sleep(every * random.random())
            while state["acked"]:
                state["acked"] = False
                await _send(ws, HEARTBEAT, state["seq"])
                await asyncio.sleep(every)
            await ws.close()  # no answer: a dead connection

        try:
            async for frame in socket_json(ws):
                op, data = frame.get("op"), frame.get("d")
                data = data if isinstance(data, dict) else {}
                if isinstance(frame.get("s"), int):
                    state["seq"] = frame["s"]
                if op == 10 and beat is None:  # hello
                    every = data.get("heartbeat_interval")
                    if not isinstance(every, (int, float)) or every <= 0:
                        raise ConnectionError("unexpected answer from the gateway")
                    await _send(ws, IDENTIFY, {
                        "token": ctx.secret("token"), "intents": INTENT_GUILD_MESSAGES,
                        "properties": {"os": "linux", "browser": "ttywall", "device": "ttywall"},
                        "presence": {"status": "invisible", "activities": [], "since": None, "afk": False}})
                    beat = asyncio.create_task(heartbeat(max(every / 1000.0, 0.05)))
                elif op == 11:
                    state["acked"] = True
                elif op == HEARTBEAT:
                    await _send(ws, HEARTBEAT, state["seq"])
                elif op in (7, 9):  # reconnect, invalid session
                    return
                elif op == 0:
                    kind = frame.get("t")
                    if kind == "READY":
                        yield None
                    elif kind in ("MESSAGE_CREATE", "MESSAGE_UPDATE", "MESSAGE_DELETE"):
                        cid = data.get("channel_id")
                        if isinstance(cid, str) and cid:
                            yield cid
            if ws.close_code in (4004, 4013, 4014):  # bad token or intents
                raise AuthError(f"the Discord gateway refused the bot (close code {ws.close_code})")
        finally:
            if beat is not None:
                beat.cancel()
                await asyncio.gather(beat, return_exceptions=True)
            await ws.close()

    async def channel_title(self, ctx: Context, cid: str) -> str:
        if cid not in self._titles:
            c = await self._get(ctx, f"/channels/{cid}")
            if not isinstance(c, dict) or not isinstance(c.get("type"), int):
                raise ValueError("unexpected answer from Discord (channel)")
            if c["type"] in DIRECT_TYPES:
                raise ValueError("direct and group messages are never read")
            if c["type"] not in TEXT_TYPES:
                raise ValueError("not a text channel or thread")
            self._titles[cid] = clean(c.get("name") or cid, 30)
        return self._titles[cid]

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        rows = await self._get(ctx, f"/channels/{cid}/messages", {"limit": str(limit)})
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from Discord (messages)")
        out: list[Msg] = []
        for raw in rows[:limit]:
            try:
                if raw.get("type", 0) not in MESSAGE_TYPES:
                    continue  # joins, pins, boosts and other events
                mid = str(raw["id"])
                ts = datetime.fromisoformat(str(raw["timestamp"])).timestamp()
                users = {str(u["id"]): _name(u) for u in (raw.get("mentions") or [])[:20]}
                text = str(raw.get("content") or "") or _embed_text(raw.get("embeds"))
                who = _name(raw.get("author"))
                if not text:  # no text and no embed: without the Message Content intent every message is so
                    text = "[attachment]" if raw.get("attachments") else "[no text]"
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("unexpected answer from Discord (message)") from None
            shown = clean(discord_text(text, users, names), TEXT_MAX)
            # mention words match the text as shown, the text with full names and the raw markup (a user id)
            hay = " ".join(dict.fromkeys((shown, clean(discord_text(text, users), TEXT_MAX),
                                          clean(text, TEXT_MAX)))).lower()
            out.append(Msg(mid, ts, person(who, names), shown, hay))
        return out
