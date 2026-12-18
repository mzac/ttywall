"""SNTP client for the ntp plugin (the only place that touches UDP sockets; docs/plugins/ntp.md). Read-only in the
only way a time query can be: one client-mode (3) packet out, one server-mode (4) packet in. Standard library only.
The packet is RFC 5905 (also read as RFC 4330 SNTP): 48 bytes, the four timestamps give offset and delay."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import struct
import time
from dataclasses import dataclass
from typing import Callable

NTP_EPOCH = 2208988800           # seconds between 1900-01-01 and 1970-01-01
PACKET = struct.Struct("!BBbb II 4s QQQQ")   # li/vn/mode, stratum, poll, precision, root delay, root dispersion, refid, 4 stamps
assert PACKET.size == 48
KISS_BACKOFF = ("RATE",)          # slow down
KISS_STOP = ("DENY", "RSTR")      # stop asking for a long while


class SntpError(Exception):
    """The server answered, but not with a usable time."""


class KissOfDeath(SntpError):
    def __init__(self, code: str) -> None:
        super().__init__(f"the server sent the kiss-o'-death code {code}")
        self.code = code


@dataclass(frozen=True)
class Reply:
    offset: float        # seconds the server's clock is ahead of ours
    delay: float         # round trip minus the server's processing time, seconds
    stratum: int
    leap: int            # 0 none, 1 a 61 s last minute, 2 a 59 s last minute, 3 alarm (unsynchronised)
    version: int
    poll: int
    precision: float     # seconds
    root_delay: float
    root_dispersion: float
    refid: str
    t1: float
    t4: float
    server_time: float   # the server's transmit time, epoch seconds


def to_ntp(t: float) -> int:
    """Epoch seconds -> 64-bit NTP timestamp (32.32 fixed point)."""
    s = int(t) + NTP_EPOCH
    return ((s & 0xFFFFFFFF) << 32) | (int((t - int(t)) * (1 << 32)) & 0xFFFFFFFF)


def from_ntp(v: int) -> float:
    """64-bit NTP timestamp -> epoch seconds; 0 stays 0.0 (not set). Eras after 2036 count from the second era."""
    if v == 0:
        return 0.0
    s = v >> 32
    if s < NTP_EPOCH - 1_000_000_000:      # a value before 1936: it wrapped (era 1, after 2036)
        s += 1 << 32
    return (s - NTP_EPOCH) + (v & 0xFFFFFFFF) / (1 << 32)


def short(v: int) -> float:
    """32-bit NTP short format (16.16) -> seconds."""
    return v / 65536.0


def build_request(t1: float, version: int = 4) -> bytes:
    return PACKET.pack((0 << 6) | (version << 3) | 3, 0, 0, 0, 0, 0, b"\0\0\0\0", 0, 0, 0, to_ntp(t1))


def refid_text(stratum: int, raw: bytes) -> str:
    """ASCII (``GPS``, ``PPS``, ``LOCL``) for stratum 0 and 1, the upstream address (dotted quad) otherwise; an IPv6
    upstream shows as the hash NTP puts there (hex)."""
    if stratum <= 1:
        t = raw.rstrip(b"\0").decode("ascii", "replace")
        return "".join(c if c.isprintable() else "?" for c in t)
    if raw == b"\0\0\0\0":
        return ""
    return str(ipaddress.IPv4Address(raw))


def maths(t1: float, t2: float, t3: float, t4: float) -> tuple[float, float]:
    """(offset, delay) from client send t1, server receive t2, server send t3, client receive t4."""
    return ((t2 - t1) + (t3 - t4)) / 2.0, (t4 - t1) - (t3 - t2)


def parse_reply(data: bytes, t1: float, t4: float) -> Reply:
    """Check and read an answer to the request sent at ``t1`` and received at ``t4``. ``SntpError`` when it is not a
    valid answer to that request, ``KissOfDeath`` for stratum 0 with a kiss code."""
    if len(data) < 48:
        raise SntpError("the answer is too short")
    b0, stratum, poll, prec, rd, rdisp, rid, _ref, org, rec, xmt = PACKET.unpack(data[:48])
    leap, version, mode = b0 >> 6, (b0 >> 3) & 7, b0 & 7
    if mode != 4 and mode != 5:
        raise SntpError(f"unexpected mode {mode}")
    if not 1 <= version <= 4:
        raise SntpError(f"unexpected version {version}")
    if org != to_ntp(t1) and org != 0:   # the server must echo our transmit stamp (anti-spoof); some echo 0 on a kiss
        raise SntpError("the answer does not match the request")
    if stratum == 0:
        code = rid.rstrip(b"\0").decode("ascii", "replace")[:4]
        raise KissOfDeath(code or "????")
    if org == 0 or xmt == 0 or rec == 0:
        raise SntpError("the server has no time to give (unsynchronised)")
    t2, t3 = from_ntp(rec), from_ntp(xmt)
    offset, delay = maths(t1, t2, t3, t4)
    return Reply(offset=offset, delay=max(0.0, delay), stratum=stratum, leap=leap, version=version, poll=poll,
                 precision=2.0 ** prec if -32 <= prec <= 8 else 0.0, root_delay=short(rd), root_dispersion=short(rdisp),
                 refid=refid_text(stratum, rid), t1=t1, t4=t4, server_time=t3)


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, want: Callable[[bytes], None]) -> None:
        self.want = want

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.want(data)

    def error_received(self, exc: Exception) -> None:   # ICMP unreachable: counts as no answer, never a crash
        self.want(b"")


async def resolve(host: str, port: int) -> tuple[int, str]:
    """(family, address) of ``host``; a literal address is not looked up."""
    try:
        ip = ipaddress.ip_address(host)
        return (socket.AF_INET6 if ip.version == 6 else socket.AF_INET), str(ip)
    except ValueError:
        pass
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    if not infos:
        raise OSError("no address")
    return infos[0][0], infos[0][4][0]


async def query(host: str, port: int = 123, *, version: int = 4, timeout: float = 2.0,
                now: Callable[[], float] = time.time) -> Reply:
    """One request. ``ConnectionError`` when nothing usable arrives in ``timeout`` seconds (or the name does not
    resolve), ``SntpError`` / ``KissOfDeath`` for an answer that says no."""
    loop = asyncio.get_running_loop()
    try:
        family, addr = await asyncio.wait_for(resolve(host, port), timeout)
    except (OSError, UnicodeError, asyncio.TimeoutError, TimeoutError):
        raise ConnectionError("cannot resolve the name") from None
    fut: asyncio.Future[Reply] = loop.create_future()
    state: dict[str, float] = {}

    def got(data: bytes) -> None:
        if fut.done():
            return
        if not data:
            fut.set_exception(ConnectionError("the host refused the packet"))
            return
        try:
            fut.set_result(parse_reply(data, state["t1"], now()))
        except KissOfDeath as e:
            fut.set_exception(e)
        except SntpError as e:
            if "match" in str(e) or "short" in str(e) or "mode" in str(e):   # not ours: keep waiting for the real one
                return
            fut.set_exception(e)

    try:
        transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(got), remote_addr=(addr, port), family=family)
    except OSError as e:
        raise ConnectionError(f"cannot send ({e.strerror or type(e).__name__})") from None
    try:
        state["t1"] = now()
        transport.sendto(build_request(state["t1"], version))
        return await asyncio.wait_for(fut, timeout)
    except (asyncio.TimeoutError, TimeoutError):
        raise ConnectionError("no reply") from None
    finally:
        transport.close()
