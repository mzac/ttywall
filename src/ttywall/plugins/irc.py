"""irc plugin: the messages of chosen channels, as they arrive (docs/plugins/irc.md). Read-only: it joins and listens.
Everything sent goes through ``_irc.line``, which has no ``PRIVMSG`` or ``NOTICE``. IRC keeps no history, so the feed
starts empty when the source connects. Private messages are dropped unread."""

from __future__ import annotations

import asyncio
import base64
import re
import ssl
from collections import deque
from datetime import datetime
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Snapshot
from ttywall.plugins._chat import (TEXT_MAX, WIDGETS, ChannelLine, ChatPlugin, Msg, common_schema, parse_channels,
                                   person)
from ttywall.plugins._irc import Connection
from ttywall.plugins._tickets import clean

CHANNEL = r"[#&][^\s,|/\x00-\x1f]{1,49}"
NICK = r"[A-Za-z\[\]\\`_^{|}][A-Za-z0-9\[\]\\`_^{|}-]{0,29}"
REGISTER_S = 45.0
IDLE_S = 600.0  # servers send PING every few minutes; this long without a byte means the connection is gone
BURST_S = 1.0   # messages arriving together are published once
KEPT = 15       # per channel: the largest ``limit``
# mIRC colour and style codes
FORMATTING = re.compile(r"\x03(\d{1,2}(,\d{1,2})?)?|\x04([0-9A-Fa-f]{6}(,[0-9A-Fa-f]{6})?)?|[\x02\x0f\x11\x16\x1d\x1e\x1f]")
REFUSED = {"403": "no such channel", "405": "too many channels", "470": "forwards to another channel", "471": "channel is full", "473": "invite only",
           "474": "banned", "475": "needs a key", "476": "bad channel name", "477": "needs a registered account",
           "489": "TLS connections only", "520": "operators only"}
SASL_FAILED = ("902", "904", "905", "906")


def fold(name: str) -> str:
    """IRC's case mapping: ``[]\\~`` are the upper case of ``{}|^``."""
    return name.lower().translate(str.maketrans("[]\\~", "{}|^"))


def plain(text: str) -> str | None:
    """The message as text: formatting removed, ``/me`` as ``* does``; None for any other CTCP query."""
    if text.startswith("\x01"):
        command, _, rest = text.strip("\x01").partition(" ")
        if command != "ACTION":
            return None
        text = "* " + rest
    return FORMATTING.sub("", text)


class IrcPlugin(ChatPlugin):
    name = "irc"
    title = "IRC"
    summary = "Messages and mentions of chosen IRC channels, as they arrive (joins and listens only)."
    keywords = ("chat", "messages", "channel", "libera", "bouncer")
    channel_id = re.compile(CHANNEL)
    secrets = {"password": "SASL password of the account (optional; sent over TLS only)"}
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "host": {"type": "string", "pattern": r"^[^\s/@]{1,253}$", "title": "Server",
                     "description": "e.g. irc.example.com", "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "6697 with TLS, 6667 without", "x-ttywall": {"order": 2, "advanced": True}},
            "tls": {"type": "boolean", "default": True, "title": "TLS",
                    "description": "Off only for a server on a trusted network; no password is sent then",
                    "x-ttywall": {"order": 3, "advanced": True}},
            "nick": {"type": "string", "pattern": f"^{NICK}$", "default": "ttywall", "title": "Nickname",
                     "description": "A _ is added when it is taken", "x-ttywall": {"order": 4}},
            "account": {"type": "string", "pattern": r"^[^\s]{1,100}$", "title": "Account",
                        "description": "SASL account name (default: the nickname)", "x-ttywall": {"order": 5}},
            **common_schema(6, CHANNEL, "channel name (#ops)"),
        },
        "required": ["host", "channels"],
    }
    widgets = dict(WIDGETS)

    def __init__(self) -> None:
        super().__init__()
        self._buffers: dict[str, deque[Msg]] = {}  # memory only, already under the privacy options
        self._count = 0

    # ---- the shared poll, fed from the buffers ----------------------------------------------------------------

    async def channel_title(self, ctx: Context, cid: str) -> str:
        return clean(cid.lstrip("#&") or cid, 30)

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        return list(self._buffers.get(cid, ()))

    def _receive(self, ctx: Context, lines: list[ChannelLine], tags: Mapping[str, str], nick: str, target: str,
                 text: str) -> bool:
        line = next((c for c in lines if fold(c.id) == fold(target)), None)
        if line is None:  # a private message, or a channel that is not listed: dropped unread
            return False
        body = plain(text)
        if body is None:
            return False
        ts = self.now()
        timed = False
        try:
            ts = datetime.fromisoformat(tags["time"]).timestamp()  # server-time: a bouncer's replay
            timed = True
        except (KeyError, ValueError, OverflowError, OSError):
            pass
        body = clean(body, TEXT_MAX)
        buffer = self._buffers.setdefault(line.id, deque(maxlen=KEPT))
        msgid = clean(tags.get("msgid") or "", 64).replace("/", "_")
        if msgid and any(m.id == msgid for m in buffer):
            return False
        if "counts" in (ctx.config.get("show"), line.show):  # the text is dropped at once
            words = [str(w).lower() for w in (ctx.config.get("mentions") or []) if str(w).strip()]
            author, body = "", next((w for w in words if w in body.lower()), "")
        else:
            author = person(nick, ctx.config.get("names") or "full")
        if not msgid:
            # a bouncer replays what is already here after a reconnect: the same time, author and text
            if timed and any((m.ts, m.author, m.text) == (ts, author, body) for m in buffer):
                return False
            self._count += 1
            msgid = f"n{self._count}"
        buffer.append(Msg(msgid, ts, author, body))
        return True

    # ---- the connection ---------------------------------------------------------------------------------------

    async def _connect(self, ctx: Context) -> Connection:
        cfg = ctx.config
        tls = cfg.get("tls", True) is not False
        context = digest = None
        if tls:
            context = ssl.create_default_context(cafile=cfg.get("ca_file") or None)
            if cfg.get("fingerprint"):
                try:
                    digest = bytes.fromhex(str(cfg["fingerprint"]).replace(":", "").strip())
                except ValueError:
                    digest = b""
                if len(digest) != 32:
                    raise ValueError("fingerprint must be a SHA-256 digest (64 hex digits)")
            if digest or cfg.get("verify") is False:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
        elif ctx.secret("password"):
            raise ValueError("a password is only sent over TLS: switch TLS on or remove the password")
        return await Connection.open(str(cfg["host"]), int(cfg.get("port") or (6697 if tls else 6667)), tls=context,
                                     fingerprint=digest, timeout=float(cfg.get("timeout") or 15))

    async def _register(self, ctx: Context, conn: Connection, lines: list[ChannelLine]) -> str:
        """Log in and join every channel; returns the nickname the server knows us by."""
        nick = wanted = str(ctx.config.get("nick") or "ttywall")
        password = ctx.secret("password") or ""
        account = str(ctx.config.get("account") or wanted)
        conn.send("CAP", "LS", "302")
        conn.send("NICK", nick)
        conn.send("USER", "ttywall", "0", "*", "ttywall status wall (read-only)")
        offered: set[str] = set()
        authenticated = False
        tries = 0
        waiting: dict[str, int] = {fold(c.id): n for n, c in enumerate(lines, 1)}
        while waiting:
            tags, sender, command, p = await conn.read()
            if command == "PING" and p:
                conn.send("PONG", p[-1])
            elif command == "ERROR":
                raise ConnectionError("the server ended the connection while logging in")
            elif command == "CAP" and len(p) >= 3:
                sub = p[1].upper()
                if sub == "LS":
                    offered |= {c.split("=", 1)[0] for c in p[-1].split()}
                    if p[2] != "*":  # the last line of the list
                        if password and "sasl" not in offered:
                            raise ValueError("the server offers no SASL: a password cannot be used")
                        want = [c for c in ("server-time", "message-tags") if c in offered]
                        want += ["sasl"] if password else []
                        if want:
                            conn.send("CAP", "REQ", " ".join(want))
                        else:
                            conn.send("CAP", "END")
                elif sub == "ACK" and password and "sasl" in p[-1].split():
                    conn.send("AUTHENTICATE", "PLAIN")
                elif sub in ("ACK", "NAK"):
                    if password:
                        raise AuthError("the server refused SASL")
                    conn.send("CAP", "END")
            elif command == "AUTHENTICATE" and p == ["+"]:
                blob = base64.b64encode(f"{account}\0{account}\0{password}".encode()).decode()
                for i in range(0, len(blob), 400):
                    conn.send("AUTHENTICATE", blob[i:i + 400])
                if len(blob) % 400 == 0:
                    conn.send("AUTHENTICATE", "+")
            elif command == "903":
                authenticated = True
                conn.send("CAP", "END")
            elif command in SASL_FAILED:
                raise AuthError(f"the server refused the account name or password (SASL, {command})")
            elif command in ("464", "465"):
                raise AuthError(f"the server refused this client ({command})")
            elif command in ("433", "436", "437") and tries < 3:
                tries += 1
                nick = f"{wanted[:26]}{'_' * tries}"
                conn.send("NICK", nick)
            elif command in ("431", "432", "433", "436", "437"):
                raise ValueError("the server refused the nickname")
            elif command == "001" and p:
                if password and not authenticated:
                    raise AuthError("the server let us in without SASL")
                nick = p[0]
                for c in lines:
                    conn.send("JOIN", c.id)
            elif command == "JOIN" and p and fold(sender) == fold(nick):
                waiting.pop(fold(p[0]), None)
            elif command in ("PRIVMSG", "NOTICE") and len(p) > 1 and fold(sender) != fold(nick):
                self._receive(ctx, lines, tags, sender, p[0], p[1])  # a bouncer replays while channels are joined
            elif command in REFUSED and len(p) > 1 and fold(p[1]) in waiting:
                raise ValueError(f"cannot join channels line {waiting[fold(p[1])]} ({REFUSED[command]})")
        return nick

    async def _open(self, ctx: Context, lines: list[ChannelLine]) -> tuple[Connection, str]:
        conn = await self._connect(ctx)
        try:
            return conn, await asyncio.wait_for(self._register(ctx, conn, lines), REGISTER_S)
        except TimeoutError:
            await conn.close()
            raise ConnectionError("the server did not finish the login and joins in time") from None
        except BaseException:
            await conn.close()
            raise

    async def run(self, ctx: Context) -> None:
        lines = parse_channels(ctx.config.get("channels"), self.channel_id)
        if not lines:
            raise ValueError("no channels configured")
        conn, nick = await self._open(ctx, lines)
        loop = asyncio.get_running_loop()
        try:
            due = loop.time()
            heard = due
            while True:
                if loop.time() >= due:
                    ctx.publish(await self.poll(ctx))
                    due = loop.time() + ctx.interval
                try:
                    tags, sender, command, p = await asyncio.wait_for(conn.read(), max(0.0, due - loop.time()))
                except TimeoutError:
                    if loop.time() - heard > IDLE_S:
                        raise ConnectionError("nothing heard from the server") from None
                    continue
                heard = loop.time()
                if command == "PING" and p:
                    conn.send("PONG", p[-1])
                elif command == "ERROR":
                    raise ConnectionError("the server ended the connection")
                elif command == "KICK" and len(p) > 1 and fold(p[1]) == fold(nick):
                    raise ConnectionError("removed from a channel (kick)")  # joins again after the back-off
                elif command == "NICK" and p and fold(sender) == fold(nick):
                    nick = p[0]
                elif command in ("PRIVMSG", "NOTICE") and len(p) > 1 and fold(sender) != fold(nick):
                    if self._receive(ctx, lines, tags, sender, p[0], p[1]):
                        due = min(due, loop.time() + BURST_S)
        finally:
            await conn.close()

    async def poll(self, ctx: Context, only: set[str] | None = None) -> Snapshot:
        return await super().poll(ctx)

    async def test(self, ctx: Context) -> str:
        lines = parse_channels(ctx.config.get("channels"), self.channel_id)
        conn, nick = await self._open(ctx, lines)
        await conn.close()
        return f"connected as {nick}; joined {len(lines)} channel(s)"
