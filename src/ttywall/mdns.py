"""Optional mDNS advertisement of the server (issue #85, docs/discovery.md).

A tiny multicast-DNS responder (stdlib only) that answers queries for the service ``_ttywall._tcp.local`` with the
server's TLS port and its addresses, so that the installer and ``ttywall-tty --discover`` can find the server on the
local network. Off by default (``server.mdns``). It answers only; it never browses and never carries a secret: the
certificate pin is NOT advertised (multicast is unauthenticated), the client still pins at pairing.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import struct
import time
from typing import Iterable

log = logging.getLogger("ttywall.mdns")

GROUP = "224.0.0.251"
PORT = 5353
SERVICE = "_ttywall._tcp.local"
TTL = 120
T_A, T_PTR, T_TXT, T_SRV, T_ANY = 1, 12, 16, 33, 255


def _name(n: str) -> bytes:
    out = b""
    for label in n.strip(".").split("."):
        b = label.encode("utf-8")[:63]
        out += bytes([len(b)]) + b
    return out + b"\0"


def _rr(name: str, rtype: int, rdata: bytes, ttl: int, flush: bool = False) -> bytes:
    return _name(name) + struct.pack(">HHIH", rtype, 1 | (0x8000 if flush else 0), ttl, len(rdata)) + rdata


def instance_name(host: str) -> str:
    return f"{host}.{SERVICE}"


def build_response(host: str, port: int, addrs: Iterable[str], ttl: int = TTL, qid: int = 0,
                   question: bytes = b"") -> bytes:
    """PTR + SRV + TXT + A records for one instance named after ``host`` (a label, no dots).

    ``question`` (the raw question section of a legacy unicast query) is repeated, as RFC 6762 6.7 asks."""
    inst = instance_name(host)
    target = f"{host}.local"
    txt = b"".join(bytes([len(s)]) + s for s in (b"v=1", b"proto=https"))
    recs = [_rr(SERVICE, T_PTR, _name(inst), ttl),
            _rr(inst, T_SRV, struct.pack(">HHH", 0, 0, port) + _name(target), ttl, True),
            _rr(inst, T_TXT, txt, ttl, True)]
    for a in addrs:
        try:
            recs.append(_rr(target, T_A, socket.inet_aton(a), ttl, True))
        except OSError:
            continue
    qd = 1 if question else 0
    return struct.pack(">HHHHHH", qid, 0x8400, qd, len(recs), 0, 0) + question + b"".join(recs)


def _read_name(d: bytes, i: int, depth: int = 0) -> tuple[str, int]:
    labels: list[str] = []
    end = None
    while True:
        if i >= len(d) or depth > 20:
            raise ValueError("bad name")
        n = d[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 == 0xC0:
            if i + 1 >= len(d):
                raise ValueError("bad pointer")
            ptr = ((n & 0x3F) << 8) | d[i + 1]
            if end is None:
                end = i + 2
            if ptr >= i:
                raise ValueError("forward pointer")
            sub, _ = _read_name(d, ptr, depth + 1)
            labels.append(sub)
            return ".".join(x for x in labels if x), end
        i += 1
        labels.append(d[i:i + n].decode("utf-8", "replace"))
        i += n
    return ".".join(labels), end if end is not None else i


def parse_questions(d: bytes) -> list[tuple[str, int]]:
    """Questions of a query packet (empty for a response or garbage)."""
    return _questions(d)[0]


def _questions(d: bytes) -> tuple[list[tuple[str, int]], list[bytes]]:
    """Questions of a query packet, and each one re-encoded without compression (to repeat it in a reply)."""
    try:
        _id, flags, qd, *_ = struct.unpack(">HHHHHH", d[:12])
        if flags & 0x8000:
            return [], []
        i, out, raw = 12, [], []
        for _ in range(min(qd, 16)):
            n, i = _read_name(d, i)
            t, _c = struct.unpack(">HH", d[i:i + 4])
            i += 4
            out.append((n.lower(), t))
            raw.append(_name(n) + struct.pack(">HH", t, 1))
        return out, raw
    except (ValueError, struct.error):
        return [], []


def parse_response(d: bytes) -> list[dict]:
    """Servers announced in a response: ``[{"host", "port", "addrs"}]`` (A records matched to SRV targets)."""
    try:
        _id, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", d[:12])
        if not flags & 0x8000:
            return []
        i = 12
        for _ in range(min(qd, 16)):
            _n, i = _read_name(d, i)
            i += 4
        srv: dict[str, tuple[int, str]] = {}
        a: dict[str, list[str]] = {}
        ptrs: set[str] = set()
        for _ in range(min(an + ns + ar, 64)):
            n, i = _read_name(d, i)
            t, _c, ttl, ln = struct.unpack(">HHIH", d[i:i + 10])
            i += 10
            rd = d[i:i + ln]
            if len(rd) != ln:
                raise ValueError("short")
            if t == T_PTR and n.lower() == SERVICE:
                ptrs.add(_read_name(d, i)[0].lower())
            elif t == T_SRV and ln >= 7 and ttl > 0:
                srv[n.lower()] = (struct.unpack(">H", rd[4:6])[0], _read_name(d, i + 6)[0].lower())
            elif t == T_A and ln == 4 and ttl > 0:
                a.setdefault(n.lower(), []).append(socket.inet_ntoa(rd))
            i += ln
        out = []
        for inst, (port, target) in srv.items():
            if inst.endswith("." + SERVICE) and (not ptrs or inst in ptrs):
                out.append({"host": inst[:-len(SERVICE) - 1], "port": port, "addrs": a.get(target, [])})
        return out
    except (ValueError, struct.error):
        return []


def local_addresses() -> list[str]:
    """Non-loopback IPv4 addresses of this host (best effort, stdlib only)."""
    found: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))  # no packet is sent: it only picks the outgoing interface
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for r in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(r[4][0])
    except OSError:
        pass
    return [a for i, a in enumerate(found) if a not in found[:i] and not a.startswith(("127.", "0."))]


class Responder(asyncio.DatagramProtocol):
    def __init__(self, host: str, port: int, addrs=None, group: str | None = GROUP, dest_port: int = PORT):
        self.host, self.port = host, port
        self.addrs = addrs or local_addresses
        self.group, self.dest_port = group, dest_port
        self.transport: asyncio.DatagramTransport | None = None
        self._last_multicast = 0.0

    def connection_made(self, transport) -> None:  # type: ignore[override]
        self.transport = transport

    def _packet(self, ttl: int = TTL, qid: int = 0) -> bytes:
        return build_response(self.host, self.port, self.addrs(), ttl, qid)

    def datagram_received(self, data: bytes, addr) -> None:  # type: ignore[override]
        qs, raw = _questions(data)
        inst = instance_name(self.host).lower()
        target = f"{self.host}.local"
        hit = [k for k, (n, t) in enumerate(qs)
               if (n in (SERVICE, inst) and t in (T_PTR, T_SRV, T_TXT, T_ANY)) or (n == target and t in (T_A, T_ANY))]
        if not hit or self.transport is None:
            return
        # a legacy (non-5353) asker gets a unicast reply with its query id, its question and a short TTL
        # (RFC 6762 6.7); others the multicast group, at most once a second (6.0)
        if addr[1] != PORT:
            self.transport.sendto(build_response(self.host, self.port, self.addrs(), 10,
                                                 struct.unpack(">H", data[:2])[0], raw[hit[0]]), addr)
        elif self.group:
            now = time.monotonic()
            if now - self._last_multicast < 1.0:
                return
            self._last_multicast = now
            self.transport.sendto(self._packet(), (self.group, self.dest_port))

    def announce(self, ttl: int = TTL) -> None:
        if self.transport is not None and self.group:
            self.transport.sendto(self._packet(ttl), (self.group, self.dest_port))


def label(name: str | None) -> str:
    n = (name or socket.gethostname().split(".")[0] or "ttywall").lower()
    n = "".join(c if c.isalnum() or c == "-" else "-" for c in n).strip("-")
    return n[:40] or "ttywall"


async def start(port: int, name: str | None = None, interface: str | None = None) -> Responder | None:
    """Open the responder, or return None (logged) when multicast is not available, e.g. in a bridged container."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        # Bound to the group, not to every address: only mDNS traffic arrives here (Linux delivers group packets to
        # a group-bound socket; sends still use the routed source address).
        sock.bind((GROUP, PORT))
        mreq = socket.inet_aton(GROUP) + socket.inet_aton(interface or "0.0.0.0")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        if interface:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
        sock.setblocking(False)
    except OSError as e:
        sock.close()
        log.warning("mDNS advertisement is off: %s", e)
        return None
    loop = asyncio.get_running_loop()
    _t, proto = await loop.create_datagram_endpoint(
        lambda: Responder(label(name), port, (lambda: [interface] if interface else local_addresses())), sock=sock)
    proto.announce()
    log.info("mDNS: advertising %s on port %s", instance_name(proto.host), port)
    return proto


def stop(r: Responder | None) -> None:
    if r is None or r.transport is None:
        return
    try:
        r.announce(0)  # goodbye
    except OSError:
        pass
    r.transport.close()
