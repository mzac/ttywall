"""A minimal, listen-only IRC client for the ``irc`` plugin (docs/plugins/irc.md).

Read-only by construction: ``line`` builds everything that is ever sent and refuses any command outside
``ALLOWED``. There is no ``PRIVMSG`` or ``NOTICE``, so it cannot speak, and it answers no CTCP query.
"""

from __future__ import annotations

import asyncio
import hashlib
import socket
import ssl

ALLOWED = ("CAP", "AUTHENTICATE", "NICK", "USER", "JOIN", "PONG", "QUIT")
LINE_LIMIT = 16384  # 512 bytes plus up to 8191 of message tags


class IrcError(ConnectionError):
    pass


def line(command: str, *params: str) -> bytes:
    if command not in ALLOWED:
        raise RuntimeError("IRC command outside the read-only allow-list")
    words = [command]
    for i, p in enumerate(params):
        if any(c in p for c in "\r\n\0"):
            raise ValueError("a line break in an IRC parameter")
        if not p or " " in p or p.startswith(":"):
            if i != len(params) - 1:
                raise ValueError("only the last IRC parameter may hold spaces")
            p = ":" + p
        words.append(p)
    return " ".join(words).encode("utf-8") + b"\r\n"


def _unescape(v: str) -> str:
    out, it = [], iter(v)
    for c in it:
        if c == "\\":
            n = next(it, "")
            c = {":": ";", "s": " ", "r": "\r", "n": "\n"}.get(n, n)
        out.append(c)
    return "".join(out)


def parse(text: str) -> tuple[dict[str, str], str, str, list[str]]:
    """One line -> (tags, nick of the sender, COMMAND, parameters)."""
    tags: dict[str, str] = {}
    if text.startswith("@"):
        raw, _, text = text[1:].partition(" ")
        for t in raw.split(";"):
            k, _, v = t.partition("=")
            tags[k] = _unescape(v)
    nick = ""
    text = text.lstrip(" ")
    if text.startswith(":"):
        prefix, _, text = text[1:].partition(" ")
        nick = prefix.split("!", 1)[0]
    head, sep, tail = text.partition(" :")
    words = head.split()
    if not words:
        return tags, nick, "", []
    return tags, nick, words[0].upper(), words[1:] + ([tail] if sep else [])


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._r, self._w = reader, writer

    @classmethod
    async def open(cls, host: str, port: int, *, tls: ssl.SSLContext | None, fingerprint: bytes | None = None,
                   timeout: float = 15.0) -> "Connection":
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                host, port, ssl=tls, server_hostname=host if tls else None, limit=LINE_LIMIT), timeout)
        except TimeoutError:
            raise IrcError(f"timeout connecting to {host}:{port}") from None
        except ssl.SSLCertVerificationError:
            raise IrcError(f"the server's certificate is not trusted ({host}:{port})") from None
        except (OSError, ssl.SSLError) as e:
            raise IrcError(f"cannot connect to {host}:{port} ({type(e).__name__})") from None
        if fingerprint is not None:  # checked before anything is sent
            peer = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
            if hashlib.sha256(peer).digest() != fingerprint:
                writer.close()
                raise IrcError(f"the server's certificate does not match the fingerprint ({host}:{port})")
        sock = writer.get_extra_info("socket")
        if sock is not None:  # no PING is in the allow-list: the system notices a dead connection
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
                if hasattr(socket, name):
                    sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
        return cls(reader, writer)

    def send(self, command: str, *params: str) -> None:
        self._w.write(line(command, *params))

    async def read(self) -> tuple[dict[str, str], str, str, list[str]]:
        try:
            raw = await self._r.readline()
        except ValueError:
            raise IrcError("the server sent an overlong line") from None
        except (OSError, ssl.SSLError) as e:
            raise IrcError(f"the connection broke ({type(e).__name__})") from None
        if not raw.endswith(b"\n"):
            raise IrcError("the server closed the connection")
        return parse(raw.rstrip(b"\r\n").decode("utf-8", "replace"))

    async def close(self) -> None:
        try:
            self.send("QUIT")
            self._w.close()
            await asyncio.wait_for(self._w.wait_closed(), 2)
        except (OSError, ssl.SSLError, TimeoutError, RuntimeError):
            self._w.transport.abort()
