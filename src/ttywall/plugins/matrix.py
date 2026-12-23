"""matrix plugin: recent messages of chosen rooms (docs/plugins/matrix.md). Read-only: ``GET`` requests of the
client-server API only, checked before every request. It never joins, sends, marks read or reports typing or
presence (``/sync``, used only with ``live``, is asked with ``set_presence=offline``). Encrypted rooms and direct
chats are refused."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, AsyncIterator
from urllib.parse import quote

import aiohttp

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._chat import (TEXT_MAX, WIDGETS, ChatPlugin, Msg, common_schema, live_schema, parse_channels,
                                   person)
from ttywall.plugins._common import read_capped
from ttywall.plugins._tickets import clean

MAX_BODY = 4 * 1024 * 1024
PREFIX = "/_matrix/client/v3"
# "!opaque:server", or "!opaque" (room version 12 and later)
ROOM_ID = r"![A-Za-z0-9._~=+-]{1,200}(:[A-Za-z0-9.\[\]:-]{1,100})?"
USER_ID = re.compile(r"@[^\s:]{1,200}:[A-Za-z0-9.\[\]:-]{1,100}")
_SEG = r"[^/?#]+"
ALLOWED = tuple(re.compile(PREFIX + p) for p in (
    r"/account/whoami", r"/sync", rf"/user/{_SEG}/account_data/m\.direct", rf"/profile/{_SEG}/displayname",
    rf"/rooms/{_SEG}/state/m\.room\.(name|canonical_alias|encryption)", rf"/rooms/{_SEG}/messages"))
FILTER = json.dumps({"types": ["m.room.message"]}, separators=(",", ":"))
MEDIA = {"m.image": "[image]", "m.file": "[file]", "m.audio": "[audio]", "m.video": "[video]",
         "m.location": "[location]"}
USER_CACHE = 500
SYNC_WAIT_MS = 30000
NOTHING: dict[str, Any] = {"types": []}
MAX_PAGE = 60
BODY_SCAN = 10 * TEXT_MAX  # what is looked at of a message (up to 64 KiB, written by anybody in the room)


def strip_reply(text: str) -> str:
    """Drop the quoted copy of the replied-to message (and its author's id) that a reply's body starts with."""
    if not text.startswith("> <@") and not text.startswith("> * <@"):
        return text
    lines = text.split("\n")
    while lines and lines[0].startswith(">"):
        lines.pop(0)
    return "\n".join(lines).lstrip("\n")


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


class MatrixPlugin(ChatPlugin):
    name = "matrix"
    title = "Matrix"
    summary = "Recent messages and mentions of chosen Matrix rooms (read-only account, unencrypted rooms)."
    keywords = ("chat", "messages", "room", "element", "synapse")
    channel_id = re.compile(ROOM_ID)
    secrets = {"token": "Access token of a dedicated account that only reads the rooms"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Homeserver URL",
                    "description": "e.g. https://matrix.example.com", "x-ttywall": {"order": 1}},
            **common_schema(2, ROOM_ID, "room id (!abc:example.com)"),
            "live": live_schema(10, False, "Also long-poll /sync so new messages show at once. Use it only with a token "
                                          "no other client uses (a sync consumes the session's device messages). "
                                          "Polling continues either way"),
        },
        "required": ["url", "channels"],
    }
    widgets = dict(WIDGETS)

    def __init__(self) -> None:
        super().__init__()
        self._users: dict[str, str] = {}
        self._titles: dict[str, str] = {}
        self._direct: set[str] | None = None

    async def _get(self, ctx: Context, path: str, params: dict[str, str] | None = None,
                   missing_ok: bool = False, timeout: float | None = None) -> dict[str, Any] | None:
        path = PREFIX + path
        if not any(p.fullmatch(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no access token set")
        base = str(ctx.config["url"]).rstrip("/")
        extra = {"timeout": aiohttp.ClientTimeout(total=timeout)} if timeout else {}
        async with ctx.http().get(f"{base}{path}", params=params, allow_redirects=False,  # never off the allow-list
                                  **extra, headers={"Authorization": f"Bearer {token}", "User-Agent": "ttywall"}) as r:
            if r.status == 401:
                raise AuthError("Matrix refused the token (HTTP 401)")
            if r.status == 429:
                raise ConnectionError("Matrix rate limited the request")
            if r.status == 404 and missing_ok:
                return None
            if r.status in (403, 404):  # not in the room, no such room: a setup error
                raise ValueError(f"Matrix refused the request (HTTP {r.status}; is the account in the room?)")
            if r.status != 200:
                raise ConnectionError(f"Matrix answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Matrix answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Matrix answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Matrix")
        return body

    def live_enabled(self, ctx: Context) -> bool:
        return bool(ctx.config.get("live", False))

    async def live_events(self, ctx: Context) -> AsyncIterator[str | None]:
        rooms = [c.id for c in parse_channels(ctx.config.get("channels"), self.channel_id)]
        sync_filter = json.dumps({"presence": NOTHING, "account_data": NOTHING, "room": {
            "rooms": rooms, "state": {**NOTHING, "lazy_load_members": True}, "ephemeral": NOTHING,
            "account_data": NOTHING,
            "timeline": {"limit": 1, "types": ["m.room.message", "m.room.redaction"]}}}, separators=(",", ":"))
        since = ""
        while True:
            params = {"filter": sync_filter, "set_presence": "offline",
                      "timeout": str(SYNC_WAIT_MS if since else 0)}
            if since:
                params["since"] = since
            body = await self._get(ctx, "/sync", params, timeout=SYNC_WAIT_MS / 1000 + 30) or {}
            token = body.get("next_batch")
            if not isinstance(token, str) or not token:
                raise ValueError("unexpected answer from Matrix (sync)")
            if not since:
                yield None
            else:
                for rid, room in _dict(_dict(body.get("rooms")).get("join")).items():
                    if _dict(_dict(room).get("timeline")).get("events"):
                        yield rid
            since = token
            await asyncio.sleep(1)  # a server that answers at once must not be asked in a tight loop

    async def _direct_rooms(self, ctx: Context) -> set[str]:
        """The rooms the account itself marks as direct chats (``m.direct``)."""
        if self._direct is None:
            me = (await self._get(ctx, "/account/whoami") or {}).get("user_id")
            if not isinstance(me, str) or not me:
                raise ValueError("unexpected answer from Matrix (whoami)")
            data = await self._get(ctx, f"/user/{quote(me, safe='')}/account_data/m.direct", missing_ok=True)
            self._direct = {r for v in (data or {}).values() if isinstance(v, list) for r in v
                            if isinstance(r, str)}
        return self._direct

    async def channel_title(self, ctx: Context, cid: str) -> str:
        if cid not in self._titles:
            if cid in await self._direct_rooms(ctx):
                raise ValueError("direct chats are never read")
            state = f"/rooms/{quote(cid, safe='')}/state/"
            name = (await self._get(ctx, state + "m.room.name", missing_ok=True) or {}).get("name")
            if not name:
                alias = await self._get(ctx, state + "m.room.canonical_alias", missing_ok=True)
                name = (alias or {}).get("alias")
            title = clean(name or "", 31).lstrip("# ")[:30]  # the widgets put the "#" in front
            if not title:  # an unmarked direct chat has neither: fail closed
                raise ValueError("a room without a name or alias is not read (it may be a direct chat); name it")
            if await self._get(ctx, state + "m.room.encryption", missing_ok=True) is not None:
                raise ValueError("encrypted rooms are not supported")
            self._titles[cid] = title
        return self._titles[cid]

    async def _user(self, ctx: Context, uid: str) -> str:
        local = clean(uid[1:].split(":", 1)[0], 40)
        if uid not in self._users:
            if not USER_ID.fullmatch(uid):
                return local
            try:
                body = await self._get(ctx, f"/profile/{quote(uid, safe='')}/displayname", missing_ok=True)
            except ConnectionError:  # rate limited or unreachable: the local part for now, asked again next time
                return local
            except ValueError:  # display names are optional
                body = None
            name = (body or {}).get("displayname")
            if len(self._users) >= USER_CACHE:
                self._users.clear()
            self._users[uid] = clean(name, 40) if isinstance(name, str) and clean(name, 40) else local
        return self._users[uid]

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        # more events than messages wanted: edits are events of their own
        body = await self._get(ctx, f"/rooms/{quote(cid, safe='')}/messages",
                               {"dir": "b", "limit": str(min(limit * 3, MAX_PAGE)), "filter": FILTER}) or {}
        chunk = body.get("chunk")
        if not isinstance(chunk, list):
            raise ValueError("unexpected answer from Matrix (messages)")
        edits: dict[tuple[str, str], dict[str, Any]] = {}  # (edited event, sender) -> newest new content
        events: list[tuple[str, float, str, dict[str, Any]]] = []
        for raw in chunk:  # newest first
            try:
                if raw.get("type") != "m.room.message":
                    continue
                content = _dict(raw.get("content"))
                if "body" not in content:
                    continue  # redacted (deleted) messages have no content left
                eid, sender = str(raw["event_id"]), str(raw["sender"])
                ts = int(raw["origin_server_ts"]) / 1000.0
                rel = _dict(content.get("m.relates_to"))
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("unexpected answer from Matrix (event)") from None
            if ts < oldest and rel.get("rel_type") != "m.replace":
                continue  # would be dropped anyway: no display name lookup for it
            if rel.get("rel_type") == "m.replace":
                edits.setdefault((str(rel.get("event_id")), sender), _dict(content.get("m.new_content")))
                continue
            events.append((eid, ts, sender, content))
        out: list[Msg] = []
        for eid, ts, sender, content in events[:limit]:
            content = edits.get((eid, sender)) or content
            kind = content.get("msgtype")
            text = MEDIA.get(kind) if isinstance(kind, str) else None
            if text is None:
                text = strip_reply(str(content.get("body") or ""))[:BODY_SCAN]
                if kind == "m.emote":
                    text = "* " + text
            ids = _dict(content.get("m.mentions")).get("user_ids")
            ids = [str(u) for u in ids[:10]] if isinstance(ids, list) else []
            shown = text if names == "full" else USER_ID.sub("@someone", text)
            shown = clean(shown, TEXT_MAX)
            # mention words also match the raw text and the mentioned user ids, whatever the names mode
            hay = " ".join(dict.fromkeys((shown, clean(text, TEXT_MAX), clean(" ".join(ids), TEXT_MAX)))).lower()
            who = "" if names == "hidden" else await self._user(ctx, sender)
            out.append(Msg(eid, ts, person(who, names), shown, hay))
        return out
