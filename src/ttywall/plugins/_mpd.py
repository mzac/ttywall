"""A minimal, read-only MPD client for the ``nowplaying`` plugin (docs/plugins/nowplaying.md).

Read-only by construction: ``line`` is the only thing that builds what is sent, and it refuses every command that is
not in ``COMMANDS``. Nothing that plays, pauses, skips, adds or changes the volume can be sent."""

from __future__ import annotations

import asyncio
import re

COMMANDS = frozenset({"password", "status", "currentsong", "playlistinfo", "idle"})
MAX_LINES = 2000           # of one answer
LINE_LIMIT = 16384         # bytes of one line
_ACK = re.compile(r"ACK \[(\d+)@\d+\]")
AUTH_CODES = (3, 4)        # ACK_ERROR_PASSWORD, ACK_ERROR_PERMISSION


class MpdError(ConnectionError):
    pass


class MpdAuthError(MpdError):
    pass


class MpdRefused(MpdError):
    """An ACK: the connection is fine and can be used again."""


def line(command: str, *args: str) -> bytes:
    """One command line. ``ValueError`` for a command outside the allow-list or an argument with a control character."""
    if command not in COMMANDS:
        raise ValueError(f"MPD command not allowed: {command!r}")
    out = [command]
    for a in args:
        if any(ord(c) < 32 or c == "\x7f" for c in a):
            raise ValueError("control character in an MPD argument")
        out.append('"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"')
    return (" ".join(out) + "\n").encode()


class Client:
    def __init__(self, host: str, port: int, *, timeout: float = 10.0) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.version = ""
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def connect(self, password: str | None = None) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, limit=LINE_LIMIT), self.timeout)
        except (OSError, asyncio.TimeoutError):
            raise MpdError(f"cannot connect to MPD (port {self.port})") from None
        hello = await self._read()
        if not hello.startswith("OK MPD "):
            raise MpdError("not an MPD server")
        self.version = hello[7:27].strip()
        if password:
            await self.command("password", password)

    async def close(self) -> None:
        w, self._reader, self._writer = self._writer, None, None
        if w is not None:
            w.close()
            try:
                await asyncio.wait_for(w.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass

    async def _read(self, timeout: float | None = None) -> str:
        assert self._reader is not None
        try:
            raw = await asyncio.wait_for(self._reader.readline(), self.timeout if timeout is None else timeout)
        except asyncio.TimeoutError:
            if timeout is not None:              # ``idle``: nothing happened
                raise
            raise MpdError("MPD does not answer") from None
        except ValueError:                       # longer than LINE_LIMIT
            raise MpdError("MPD sent a line that is too long") from None
        if not raw.endswith(b"\n"):
            raise MpdError("MPD closed the connection")
        return raw[:-1].decode("utf-8", "replace")

    async def _send(self, data: bytes) -> None:
        if self._writer is None:
            raise MpdError("not connected")
        self._writer.write(data)
        await asyncio.wait_for(self._writer.drain(), self.timeout)

    async def _answer(self, command: str, first: str | None = None) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for _ in range(MAX_LINES):
            text = first if first is not None else await self._read()
            first = None
            if text == "OK":
                return out
            ack = _ACK.match(text)
            if ack:                              # the server's text is never repeated
                if int(ack.group(1)) in AUTH_CODES:
                    raise MpdAuthError("MPD refused the password" if command == "password"
                                       else "MPD does not allow reading without a password")
                raise MpdRefused(f"MPD refused the {command} command")
            key, sep, value = text.partition(": ")
            if not sep:
                raise MpdError("unexpected answer from MPD")
            out.append((key, value))
        raise MpdError("MPD sent too much")

    async def command(self, command: str, *args: str) -> list[tuple[str, str]]:
        await self._send(line(command, *args))
        return await self._answer(command)

    async def idle(self, subsystems: tuple[str, ...], timeout: float) -> bool:
        """Waits for a change; False when nothing happened in ``timeout`` seconds. After False the connection is still
        idling and must be closed (MPD accepts no further command)."""
        await self._send(line("idle", *subsystems))
        try:
            first = await self._read(timeout)
        except asyncio.TimeoutError:
            return False
        await self._answer("idle", first)
        return True


def songs(pairs: list[tuple[str, str]]) -> list[dict[str, str]]:
    """The songs of a ``currentsong`` or ``playlistinfo`` answer: each starts with ``file``; of a tag given twice the
    first value counts."""
    out: list[dict[str, str]] = []
    for k, v in pairs:
        if k == "file" or not out:
            out.append({})
        out[-1].setdefault(k, v)
    return out
