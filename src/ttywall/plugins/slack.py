"""slack plugin: recent messages of chosen channels (docs/plugins/slack.md). Read-only: ``GET`` requests to
``conversations.history``, ``conversations.info`` and ``users.info`` only, checked before every request. With an
app-level token it also uses Socket Mode: ``apps.connections.open`` (a POST that only hands out a websocket address),
and on the websocket nothing but the acknowledgement of each envelope."""

from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._chat import (TEXT_MAX, WIDGETS, ChatPlugin, Msg, attachment_text, common_schema, live_schema,
                                   person, socket_json, socket_url)
from ttywall.plugins._common import read_capped
from ttywall.plugins._tickets import clean

DEFAULT_URL = "https://slack.com/api"
MAX_BODY = 4 * 1024 * 1024
ALLOWED = (re.compile(r"^/conversations\.history$"), re.compile(r"^/conversations\.info$"),
           re.compile(r"^/users\.info$"))
AUTH_ERRORS = {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}
# message subtypes that are events, not something a person wrote
SKIP_SUBTYPES = {"channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name",
                 "channel_archive", "channel_unarchive", "group_join", "group_leave", "pinned_item",
                 "message_deleted"}
USER_CACHE = 500


def slack_text(text: str, users: dict[str, str], names: str = "full") -> str:
    """Slack's mrkdwn to plain text: mentions become ``@name`` (under the ``names`` privacy mode, ``@someone`` when
    hidden), links their label, entities decoded."""
    def tok(m: re.Match[str]) -> str:
        body = m.group(1)
        if body.startswith("@"):
            uid = body[1:].split("|")[0]
            name = body.split("|", 1)[1] if "|" in body else users.get(uid, "")
            return "@" + ((person(name, names) if name else uid) if names != "hidden" else "someone")
        if body.startswith("!date"):  # <!date^1700000000^{date}|fallback text>
            return body.split("|", 1)[1] if "|" in body else ""
        if body.startswith("!"):
            word = body[1:].split("|")[0]
            return "@" + (word if word in ("here", "channel", "everyone") else (body.split("|")[-1].lstrip("@") or "group"))
        if body.startswith("#"):
            return "#" + (body.split("|", 1)[1] if "|" in body else body[1:])
        return body.split("|", 1)[1] if "|" in body else "[link]"
    out = re.sub(r"<([^<>]{1,300})>", tok, text)
    return out.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


class SlackPlugin(ChatPlugin):
    name = "slack"
    title = "Slack"
    summary = "Recent messages and mentions of chosen Slack channels (read-only bot)."
    keywords = ("chat", "messages", "channel", "bot")
    live_gap = 5.0  # conversations.history is rate limited
    secrets = {"token": "Slack bot token (xoxb-...) with channels:history, channels:read, users:read only",
               "app_token": "Optional app-level token (xapp-...) with connections:write only, for live updates"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "format": "uri", "default": DEFAULT_URL, "title": "API URL",
                    "description": "https://slack.com/api (change only for a proxy)",
                    "x-ttywall": {"order": 1, "advanced": True}},
            **common_schema(2),
            "live": live_schema(10, True, "With an app-level token set, use Socket Mode so new messages show at once. "
                                         "Polling continues either way"),
        },
        "required": ["channels"],
    }
    widgets = dict(WIDGETS)

    def __init__(self) -> None:
        super().__init__()
        self._users: dict[str, str] = {}
        self._titles: dict[str, str] = {}

    async def _get(self, ctx: Context, method: str, params: dict[str, str]) -> dict[str, Any]:
        path = "/" + method
        if not any(p.match(path) for p in ALLOWED):  # read-only: nothing else is ever requested
            raise RuntimeError("request outside the read-only allow-list")
        token = ctx.secret("token")
        if not token:
            raise AuthError("no bot token set")
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        async with ctx.http().get(f"{base}{path}", params=params,
                                  headers={"Authorization": f"Bearer {token}", "User-Agent": "ttywall"}) as r:
            if r.status == 429:
                raise ConnectionError(f"Slack rate limited the request (retry after {clean(r.headers.get('Retry-After', ''), 6)} s)")
            if r.status in (401, 403):
                raise AuthError(f"Slack refused the token (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Slack answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Slack answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("Slack answered non-JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("ok"), bool):
            raise ValueError("unexpected answer from Slack")
        if not body["ok"]:
            err = clean(body.get("error") or "unknown", 40)
            if err in AUTH_ERRORS:
                raise AuthError(f"Slack refused the token ({err})")
            raise ValueError(f"Slack: {err}")  # e.g. missing_scope, not_in_channel, channel_not_found
        return body

    def live_enabled(self, ctx: Context) -> bool:
        return bool(ctx.config.get("live", True)) and bool(ctx.secret("app_token"))

    async def _socket_address(self, ctx: Context) -> str:
        base = str(ctx.config.get("url") or DEFAULT_URL).rstrip("/")
        async with ctx.http().request("POST", f"{base}/apps.connections.open", allow_redirects=False,
                                      headers={"Authorization": f"Bearer {ctx.secret('app_token')}",
                                               "User-Agent": "ttywall"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"Slack refused the app token (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"Slack answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the Slack answer")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or body.get("ok") is not True:
            err = clean(body.get("error"), 40) if isinstance(body, dict) else ""
            if err in AUTH_ERRORS | {"not_allowed_token_type", "missing_scope"}:
                raise AuthError(f"Slack refused the app token ({err})")
            raise ConnectionError("Slack gave no Socket Mode address")
        return socket_url(body.get("url"), base)

    async def live_events(self, ctx: Context) -> AsyncIterator[str | None]:
        ws = await ctx.http().ws_connect(await self._socket_address(ctx), heartbeat=30, max_msg_size=1024 * 1024)
        try:
            async for envelope in socket_json(ws):
                eid = envelope.get("envelope_id")
                if isinstance(eid, str) and eid:
                    await ws.send_json({"envelope_id": eid})  # the only thing ever sent
                kind = envelope.get("type")
                if kind == "hello":
                    yield None
                elif kind == "disconnect":
                    return
                elif kind == "events_api":
                    payload = envelope.get("payload")
                    event = payload.get("event") if isinstance(payload, dict) else None
                    if isinstance(event, dict) and event.get("type") == "message":
                        cid = event.get("channel")
                        if isinstance(cid, str) and cid:
                            yield cid
        finally:
            await ws.close()

    async def channel_title(self, ctx: Context, cid: str) -> str:
        if cid not in self._titles:
            c = (await self._get(ctx, "conversations.info", {"channel": cid})).get("channel")
            if not isinstance(c, dict):
                raise ValueError("unexpected answer from Slack (channel)")
            if c.get("is_im") or c.get("is_mpim"):
                raise ValueError("direct messages are never read")
            self._titles[cid] = clean(c.get("name") or cid, 30)
        return self._titles[cid]

    async def _user(self, ctx: Context, uid: str) -> str:
        if uid not in self._users:
            try:
                u = (await self._get(ctx, "users.info", {"user": uid})).get("user")
            except ConnectionError:  # rate limited or unreachable: the id for now, asked again next time
                return clean(uid, 40)
            except ValueError:  # such as missing_scope: names are optional
                u = None
            u = u if isinstance(u, dict) else {}
            p = u.get("profile") if isinstance(u.get("profile"), dict) else {}
            name = p.get("display_name") or u.get("real_name") or u.get("name") or uid
            if len(self._users) >= USER_CACHE:
                self._users.clear()
            self._users[uid] = clean(name, 40)
        return self._users[uid]

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        body = await self._get(ctx, "conversations.history",
                               {"channel": cid, "limit": str(limit), "oldest": f"{oldest:.6f}"})
        rows = body.get("messages")
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from Slack (messages)")
        out: list[Msg] = []
        for raw in rows:
            try:
                if raw.get("subtype") in SKIP_SUBTYPES:
                    continue
                ts = float(raw["ts"])
                uid = str(raw.get("user") or "")
                text = str(raw.get("text") or "") or attachment_text(raw.get("attachments"))
                mention_ids = set(re.findall(r"<@([A-Z0-9]{1,20})", text))
                who = raw.get("username") or (raw.get("bot_profile") or {}).get("name") or ""
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("unexpected answer from Slack (message)") from None
            if uid and names != "hidden":
                who = await self._user(ctx, uid)
            for m in sorted(mention_ids)[:10] if names != "hidden" else ():
                await self._user(ctx, m)
            shown = clean(slack_text(text, self._users, names), TEXT_MAX)
            # mention words match the text as shown, the text with full names (a person's name still matches
            # under initials) and the raw markup (a user id such as U0123ABCD matches in every mode)
            full = clean(slack_text(text, self._users), TEXT_MAX)
            hay = " ".join(dict.fromkeys((shown, full, clean(text, TEXT_MAX)))).lower()
            out.append(Msg(str(raw["ts"]), ts, person(str(who), names), shown, hay))
        return out
