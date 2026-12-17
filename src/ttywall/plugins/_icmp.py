"""ICMP echo and name resolution for the ping plugin (the only place that touches sockets; docs/plugins/ping.md).

Unprivileged ICMP datagram sockets: no root and no ``CAP_NET_RAW``, but the kernel only allows them when the process
group is inside ``net.ipv4.ping_group_range``. The kernel owns the identifier and (for ICMPv6) the checksum.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import struct
from typing import Callable

PAYLOAD = b"ttywall-ping\x00\x00\x00\x00"



class IcmpUnavailable(Exception):
    """The kernel does not let this process open an ICMP datagram socket (``net.ipv4.ping_group_range``)."""


def checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def build_echo(family: int, seq: int, ident: int = 0) -> bytes:
    """An echo request. The kernel replaces the identifier of a datagram socket and, for ICMPv6, the checksum."""
    typ = 128 if family == socket.AF_INET6 else 8
    head = struct.pack("!BBHHH", typ, 0, 0, ident, seq & 0xFFFF)
    return struct.pack("!BBHHH", typ, 0, checksum(head + PAYLOAD), ident, seq & 0xFFFF) + PAYLOAD


def parse_echo_reply(family: int, data: bytes, seq: int) -> bool:
    """True when ``data`` (an ICMP message, no IP header: what a datagram socket delivers) is the echo reply to
    sequence number ``seq``."""
    if len(data) < 8:
        return False
    typ, code, _ck, _ident, rseq = struct.unpack("!BBHHH", data[:8])
    return typ == (129 if family == socket.AF_INET6 else 0) and code == 0 and rseq == seq & 0xFFFF


def open_icmp_socket(family: int, addr: str) -> socket.socket:
    """A non-blocking unprivileged ICMP socket connected to ``addr``. ``IcmpUnavailable`` when not permitted."""
    proto = socket.IPPROTO_ICMPV6 if family == socket.AF_INET6 else socket.IPPROTO_ICMP
    try:
        s = socket.socket(family, socket.SOCK_DGRAM, proto)
    except PermissionError as e:
        raise IcmpUnavailable("not permitted: net.ipv4.ping_group_range does not include this group") from e
    except OSError as e:  # no such protocol / address family in this container
        raise IcmpUnavailable(f"unavailable ({e.strerror or type(e).__name__})") from e
    try:
        s.setblocking(False)
        s.connect((addr, 0))
    except OSError:
        s.close()
        raise
    return s


SockFactory = Callable[[int, str], "socket.socket"]


async def icmp_probes(factory: SockFactory, family: int, addr: str, count: int, timeout: float, gap: float
                      ) -> list[float | None]:
    """``count`` echoes one after the other -> round trip in ms per probe, ``None`` for a lost one."""
    loop = asyncio.get_running_loop()
    sock = factory(family, addr)
    out: list[float | None] = []
    try:
        for seq in range(1, count + 1):
            if seq > 1 and gap:
                await asyncio.sleep(gap)
            started = loop.time()
            try:
                await asyncio.wait_for(loop.sock_sendall(sock, build_echo(family, seq)), timeout)
                out.append(await asyncio.wait_for(_await_reply(loop, sock, family, seq, started), timeout))
            except (asyncio.TimeoutError, TimeoutError):
                out.append(None)
            except OSError:  # unreachable, no route, buffer full: a lost probe
                out.append(None)
    finally:
        sock.close()
    return out


async def _await_reply(loop: asyncio.AbstractEventLoop, sock: socket.socket, family: int, seq: int, started: float
                       ) -> float:
    while True:
        data = await loop.sock_recv(sock, 512)
        if parse_echo_reply(family, data, seq):
            return (loop.time() - started) * 1000


async def resolve(host: str) -> tuple[int, str]:
    """-> (address family, address text). ``OSError`` when the name does not resolve; IPv4 is preferred."""
    try:
        ip = ipaddress.ip_address(host)
        return (socket.AF_INET6 if ip.version == 6 else socket.AF_INET), str(ip)
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    fam, _t, _p, _c, sa = sorted(infos, key=lambda i: i[0] != socket.AF_INET)[0]
    return fam, str(sa[0])
