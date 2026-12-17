"""Fakes for the ping plugin (synthetic): a localhost TCP listener and an injected ICMP socket factory whose other
end answers echo requests like the kernel would."""

from __future__ import annotations

import asyncio
import socket
import struct
from typing import Callable


class FakeTcp:
    """Accepts connections on a local port and closes them at once; records how many arrived."""

    def __init__(self) -> None:
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.connections = 0
        self.bytes_received = 0
        self.violations: list[bytes] = []  # anything a client sent: a probe must connect and close, nothing else

    async def start(self) -> int:
        async def on_conn(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            self.connections += 1
            try:
                data = await asyncio.wait_for(r.read(10), 0.05)
                self.bytes_received += len(data)
                if data:
                    self.violations.append(data)
            except (asyncio.TimeoutError, TimeoutError):
                pass
            w.close()

        self.server = await asyncio.start_server(on_conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


async def closed_port() -> int:
    """A local port nothing listens on."""
    s = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = s.sockets[0].getsockname()[1]
    s.close()
    await s.wait_closed()
    return port


class FakeIcmp:
    """``factory(family, addr)`` returns one end of a datagram socketpair; the other end answers echo requests.
    ``lose`` is a set of 1-based probe sequence numbers that get no answer, ``deny`` makes the factory raise what the
    plugin turns into 'ICMP not permitted'."""

    def __init__(self, deny: Callable[[], Exception] | None = None) -> None:
        self.deny = deny
        self.lose: set[int] = set()
        self.delay = 0.0
        self.opened: list[tuple[int, str]] = []
        self.requests: list[tuple[int, int]] = []  # (type, seq)
        self.garbage = False
        self.closed = 0
        self._peers: list[socket.socket] = []

    def factory(self, family: int, addr: str) -> socket.socket:
        if self.deny:
            raise self.deny()
        self.opened.append((family, addr))
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        a.setblocking(False)
        b.setblocking(False)
        self._peers.append(b)
        loop = asyncio.get_running_loop()

        def on_request() -> None:
            try:
                data = b.recv(512)
            except OSError:
                return
            typ, _code, _ck, ident, seq = struct.unpack("!BBHHH", data[:8])
            self.requests.append((typ, seq))
            if seq in self.lose:
                return
            reply_type = 129 if family == socket.AF_INET6 else 0
            reply = struct.pack("!BBHHH", reply_type, 0, 0, ident, seq) + data[8:]

            def send(pkt: bytes) -> None:
                try:
                    b.send(pkt)
                except OSError:
                    pass

            if self.garbage:
                send(b"\x00\x01")  # too short: ignored; the real reply follows
            if self.delay:
                loop.call_later(self.delay, send, reply)
            else:
                send(reply)

        loop.add_reader(b, on_request)
        return a

    def close(self) -> None:
        loop = asyncio.get_running_loop()
        for b in self._peers:
            loop.remove_reader(b)
            b.close()
