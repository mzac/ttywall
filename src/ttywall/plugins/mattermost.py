"""mattermost plugin: recent posts of chosen channels (docs/plugins/mattermost.md). Read-only: ``GET`` requests
to ``/api/v4/channels/<id>``, ``/channels/<id>/posts`` and ``/users/<id>`` only, checked before every request. With
``live`` the websocket ``/api/v4/websocket`` is opened as well; nothing is ever sent on it."""

from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._chat import (TEXT_MAX, WIDGETS, ChatPlugin, Msg, attachment_text, common_schema, live_schema,
                                   person, socket_json)
from ttywall.plugins._common import read_capped
from ttywall.plugins._tickets import clean

MAX_BODY = 4 * 1024 * 1024
ALLOWED = (re.compile(r"^/api/v4/channels/[A-Za-z0-9_-]{1,40}$"),
           re.compile(r"^/api/v4/channels/[A-Za-z0-9_-]{1,40}/posts$"),
           re.compile(r"^/api/v4/users/[A-Za-z0-9_-]{1,40}$"))
USER_CACHE = 500


class MattermostPlugin(ChatPlugin):
    name = "mattermost"
    title = "Mattermost"
    summary = "Recent posts and mentions of chosen Mattermost channels (read-only account)."
    keywords = ("chat", "messages", "channel", "bot")
    secrets = {"token": "Personal access token or bot token of an account that can only read the channels"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Server URL",
                    "description": "e.g. https://chat.example.com", "x-ttywall": {"order": 1}},
            **common_schema(2),
            "live": live_schema(10, False, "Also listen on the websocket so new posts show at once. The account then "
                                          "appears online. Polling continues either way"),
        },
        "required": ["url", "channels"],
    }
    widgets = dict(WIDGETS)

    def __init__(self) -> None:
        super().__init__()
        self._users: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    async def _get(self, ctx: Context, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no access token set")
        base = str(ctx.config["url"]).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params,
                                  headers={"Authorization": f"Bearer {token}", "User-Agent": "ttywall"}) as r:
            if r.status == 401:
                raise AuthError("Mattermost refused the token (HTTP 401)")
            if r.status == 429:
                raise ConnectionError("Mattermost rate limited the request")
            if r.status in (403, 404):  # not a member, no such channel: a setup error, not a passing outage
                raise ValueError(f"Mattermost refused the request (HTTP {r.status}; is the account a member?)")
            if r.status != 200:
                raise ConnectionError(f"Mattermost answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Mattermost answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Mattermost answered non-JSON") from None
        if not isinstance(body, dict):
            raise ValueError("unexpected answer from Mattermost")
        return body

    def live_enabled(self, ctx: Context) -> bool:
        return bool(ctx.config.get("live", False))

    async def live_events(self, ctx: Context) -> AsyncIterator[str | None]:
        token = ctx.secret("token")
        if not token:
            raise AuthError("no access token set")
        base = str(ctx.config["url"]).rstrip("/")
        # the token goes in the upgrade request, so no message (not even an authentication one) is ever sent
        ws = await ctx.http().ws_connect("ws" + base.removeprefix("http") + "/api/v4/websocket", heartbeat=30,
                                         headers={"Authorization": f"Bearer {token}", "User-Agent": "ttywall"},
                                         max_msg_size=1024 * 1024)
        try:
            async for event in socket_json(ws):
                kind = event.get("event")
                if kind == "hello":
                    yield None
                elif kind in ("posted", "post_edited", "post_deleted"):
                    where = event.get("broadcast")
                    cid = where.get("channel_id") if isinstance(where, dict) else None
                    if isinstance(cid, str) and cid:
                        yield cid
        finally:
            await ws.close()

    async def channel_title(self, ctx: Context, cid: str) -> str:
        if cid not in self._titles:
            c = await self._get(ctx, f"/api/v4/channels/{cid}")
            if c.get("type") in ("D", "G"):
                raise ValueError("direct and group messages are never read")
            self._titles[cid] = clean(c.get("display_name") or c.get("name") or cid, 30)
        return self._titles[cid]

    async def _user(self, ctx: Context, uid: str) -> str:
        if uid not in self._users:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", uid):
                return ""
            try:
                u = await self._get(ctx, f"/api/v4/users/{uid}")
                name = u.get("username") or ""
            except ConnectionError:  # rate limited or unreachable: no name for now, asked again next time
                return ""
            except ValueError:  # names are optional
                name = ""
            if len(self._users) >= USER_CACHE:
                self._users.clear()
            self._users[uid] = clean(name, 40)
        return self._users[uid]

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        body = await self._get(ctx, f"/api/v4/channels/{cid}/posts", {"per_page": str(limit)})
        order, posts = body.get("order"), body.get("posts")
        if not isinstance(order, list) or not isinstance(posts, dict):
            raise ValueError("unexpected answer from Mattermost (posts)")
        out: list[Msg] = []
        for pid in order[:limit]:
            try:
                p = posts[pid]
                if str(p.get("type") or "").startswith("system_") or p.get("delete_at"):
                    continue  # system posts (joins, header changes) and deleted ones; attachments stay
                ts = int(p["create_at"]) / 1000.0
                props = p.get("props") if isinstance(p.get("props"), dict) else {}
                text = str(p.get("message") or "") or attachment_text(props.get("attachments"))
                uid = str(p.get("user_id") or "")
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("unexpected answer from Mattermost (post)") from None
            who = "" if names == "hidden" else await self._user(ctx, uid)
            out.append(Msg(str(pid), ts, person(who, names), clean(text, TEXT_MAX)))
        return out
