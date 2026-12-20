"""``ttywall relay udp|forward``: a stdlib UDP forwarder (docs/plugins/weatherflow.md, docs/docker.md).

Hub broadcasts (WeatherFlow Tempest, UDP 50222) do not reach a container on a Docker bridge network. This runs in
a second container with host networking, receives the datagrams and sends each one unchanged to a unicast address
(the ttywall container's published port). It never parses a packet, keeps nothing, and logs only counts.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import signal
import socket
import struct
import sys
from dataclasses import dataclass, field
from typing import Sequence

log = logging.getLogger("ttywall.relay")

MAX_SIZE = 8 * 1024    # default cap; a Tempest packet is well under 1 KiB (the source itself takes at most 4 KiB)
STATS_EVERY = 300.0  # seconds between the count lines
MAX_QUEUED = 256 * 1024  # bytes waiting to be sent before new datagrams are dropped
RESOLVE_EVERY = 60.0  # seconds between lookups of a target given as a name


SENDER_MAGIC = b"TTYRLY\x01"  # header of a datagram forwarded with ``sender=1``: magic, family (4|6), port, address
IP_MULTICAST_ALL = 49  # Linux: deliver only groups this socket joined (not every group joined on the host)
IPV6_MULTICAST_ALL = 29  # the same for IPv6
PRESETS = {  # name -> (groups, port)
    "mdns": (("224.0.0.251", "ff02::fb"), 5353),
    "ssdp": (("239.255.255.250",), 1900),
}


def wrap_sender(addr: tuple, data: bytes) -> bytes:
    """Prefix ``data`` with the original sender (the optional ``sender=1`` form)."""
    ip = ipaddress.ip_address(addr[0].split("%")[0])
    return SENDER_MAGIC + bytes([ip.version]) + struct.pack("!H", addr[1]) + ip.packed + data


def unwrap_sender(frame: bytes) -> tuple[tuple[str, int], bytes]:
    """Inverse of :func:`wrap_sender`: ``((address, port), payload)``; ValueError if it is not wrapped."""
    n = len(SENDER_MAGIC)
    if not frame.startswith(SENDER_MAGIC) or len(frame) < n + 3 or frame[n] not in (4, 6):
        raise ValueError("not a relay frame")
    size = 4 if frame[n] == 4 else 16
    end = n + 3 + size
    if len(frame) < end:
        raise ValueError("truncated relay frame")
    port = struct.unpack("!H", frame[n + 1:n + 3])[0]
    return (str(ipaddress.ip_address(frame[n + 3:end])), port), frame[end:]


@dataclass
class Rule:
    """One forward: where to receive (a unicast address, or multicast groups on a port) and where to send."""
    target: tuple[str, int]
    listen: tuple[str, int] = ("0.0.0.0", 50222)
    groups: tuple[str, ...] = ()
    iface: str | None = None
    sender: bool = False
    max_size: int = 8 * 1024
    label: str = field(default="")


def parse_forward(text: str, default_iface: str | None = None, default_max: int = 8 * 1024) -> Rule:
    """``SOURCE>TARGET[,option=value ...]``. SOURCE: ``udp:[HOST:]PORT``, ``mdns``, ``ssdp``, ``mcast:GROUP:PORT``;
    TARGET ``host:port``; options ``iface`` (name or IPv4 address), ``sender`` (1: prefix the sender), ``max-size``."""
    head, *opts = [x.strip() for x in text.split(",")]
    src, gt, dst = head.partition(">")
    src, dst = src.strip(), dst.strip()
    if not gt or not src or not dst:
        raise ValueError(f"forward must look like SOURCE>host:port: {text!r}")
    rule = Rule(target=parse_addr(dst, "127.0.0.1"), iface=default_iface, max_size=default_max, label=src)
    if src in PRESETS:
        rule.groups, port = PRESETS[src]
        rule.listen = ("0.0.0.0", port)
    elif src.startswith("mcast:"):
        group, port = parse_addr(src[6:], "")
        if not group:
            raise ValueError(f"mcast needs GROUP:PORT: {text!r}")
        try:
            ok = ipaddress.ip_address(group).is_multicast
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"not a multicast group address: {group!r}")
        rule.groups, rule.listen = (group,), ("0.0.0.0", port)
    elif src.startswith("udp:"):
        rule.listen = parse_addr(src[4:])
    else:
        raise ValueError(f"unknown source {src!r} (udp:PORT, mdns, ssdp, mcast:GROUP:PORT)")
    for o in opts:
        k, eq, v = o.partition("=")
        if not eq:
            raise ValueError(f"option needs key=value: {o!r}")
        k, v = k.strip(), v.strip()
        if k == "iface":
            rule.iface = v or None
        elif k == "sender":
            if v.lower() not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
                raise ValueError(f"sender must be 1 or 0: {v!r}")
            rule.sender = v.lower() in ("1", "true", "yes", "on")
        elif k == "max-size":
            try:
                rule.max_size = int(v)
            except ValueError:
                raise ValueError(f"max-size is not a number: {v!r}") from None
            if not 0 < rule.max_size < 65536:
                raise ValueError(f"max-size out of range: {v!r}")
        else:
            raise ValueError(f"unknown option {k!r} (iface, sender, max-size)")
    if rule.target[0] and _is_lan_destination(rule.target[0]):
        raise ValueError("the target must be a unicast address: the relay never sends to the LAN")
    return rule


def _is_lan_destination(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # a name: checked after resolving
    return ip.is_multicast or str(ip) == "255.255.255.255"


def _ifindex(iface: str) -> int:
    """Index of an interface given by name, number or (Linux) one of its IPv4 addresses. OSError if unknown."""
    if iface.isdigit():
        return int(iface)
    try:
        want = ipaddress.IPv4Address(iface).packed
    except ValueError:
        want = None
    if want is not None:  # an address: find the interface that has it (SIOCGIFADDR, the primary address)
        import fcntl

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for idx, name in socket.if_nameindex():
                try:
                    got = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))[20:24]
                except OSError:
                    continue
                if got == want:
                    return idx
        raise OSError(f"no network interface has the address {iface}")
    try:
        return socket.if_nametoindex(iface)
    except OSError:
        raise OSError(f"unknown network interface {iface!r}") from None


def _default_ifindex_v6(routes: str = "/proc/net/ipv6_route") -> int:
    """Index of the interface of the IPv6 default route: an IPv6 group is bound with its interface (a link-local group
    such as ``ff02::fb`` cannot be bound without one). OSError if the host has no IPv6 default route."""
    try:
        with open(routes, encoding="ascii") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) == 10 and parts[0] == "0" * 32 and parts[1] == "00" and parts[9] != "lo":
            try:
                return socket.if_nametoindex(parts[9])
            except OSError:
                continue
    raise OSError("no IPv6 default route: set iface= for an IPv6 group")


def multicast_socket(group: str, port: int, iface: str | None = None) -> socket.socket:
    """A receive-only socket joined to ``group`` on ``iface`` (a name, or one of its IPv4 addresses).
    Nothing is ever sent from it; the kernel is asked to deliver only the groups this socket joined."""
    ip = ipaddress.ip_address(group)
    if not ip.is_multicast:
        raise ValueError(f"{group} is not a multicast group")
    addr = str(ip)  # bound below: the group's canonical address, never a wildcard
    v6 = ip.version == 6
    s = socket.socket(socket.AF_INET6 if v6 else socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):  # other listeners of the same port (avahi, a second relay)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        if v6:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                s.setsockopt(socket.IPPROTO_IPV6, IPV6_MULTICAST_ALL, 0)
            except OSError:
                pass
            idx = _ifindex(iface) if iface else _default_ifindex_v6()
            s.bind((addr, port, 0, idx))  # the group itself on one interface, never every address of the host
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, ip.packed + struct.pack("@I", idx))
        else:
            try:
                s.setsockopt(socket.IPPROTO_IP, IP_MULTICAST_ALL, 0)
            except OSError:
                pass
            s.bind((addr, port))  # the group address: only datagrams sent to it arrive
            local, idx = b"\0\0\0\0", 0
            if iface:
                try:
                    local = ipaddress.IPv4Address(iface).packed
                except ValueError:
                    idx = _ifindex(iface)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, 
                         struct.pack("4s4si", ip.packed, local, idx))
        s.setblocking(False)
        return s
    except BaseException:
        s.close()
        raise


def parse_addr(text: str, default_host: str = "0.0.0.0") -> tuple[str, int]:
    """``host:port``, ``:port`` or ``port``; IPv6 as ``[::1]:port``."""
    host, sep, port = text.rpartition(":")
    if not sep:
        host, port = default_host, text
    host = host.strip("[]") or default_host
    try:
        n = int(port)
    except ValueError:
        raise ValueError(f"not a host:port address: {text!r}") from None
    if not 0 < n < 65536:
        raise ValueError(f"port out of range: {text!r}")
    return host, n


class Relay(asyncio.DatagramProtocol):
    def __init__(self, target: tuple[str, int], max_size: int = MAX_SIZE, sender: bool = False) -> None:
        self.target = target
        self.max_size = max_size
        self.sender = sender  # prefix each datagram with its original sender (off: bytes pass unchanged)
        self.forwarded = 0
        self.dropped = 0
        self.errors = 0
        self._rx: asyncio.DatagramTransport | None = None
        self._tx: asyncio.DatagramTransport | None = None
        self._tx_port: int | None = None
        self.own_ports: set[int] = set()  # send ports of every relay in this process (serve_rules): no loops

    def attach(self, rx: asyncio.DatagramTransport | None, tx: asyncio.DatagramTransport,
               tx_port: int | None = None) -> None:
        self._rx, self._tx, self._tx_port = rx, tx, tx_port

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if not data or len(data) > self.max_size or self._tx is None:
            self.dropped += 1
            return
        if addr[1] == self._tx_port or addr[1] in self.own_ports or self._tx.get_write_buffer_size() > MAX_QUEUED:
            # our own packet came back (--to points at --listen, or at another rule's source), or the target is
            # not keeping up
            self.dropped += 1
            return
        try:
            self._tx.sendto(wrap_sender(addr, data) if self.sender else data, self.target)
            self.forwarded += 1
        except Exception:  # noqa: BLE001 (one bad send must not stop the relay)
            self.errors += 1

    def error_received(self, exc: Exception) -> None:
        self.errors += 1

    def summary(self) -> str:
        return f"forwarded {self.forwarded}, dropped {self.dropped}, errors {self.errors}"


async def _resolve(loop: asyncio.AbstractEventLoop, target: tuple[str, int],
                   prefer: int | None = None) -> tuple[int, tuple]:
    """(family, sockaddr) of a datagram address of ``target``, of family ``prefer`` when it has one. Resolved
    here, not in ``sendto``: a name there would be looked up, blocking, for every packet."""
    infos = await loop.getaddrinfo(target[0], target[1], type=socket.SOCK_DGRAM)
    if not infos:
        raise OSError(f"cannot resolve {target[0]}")
    family, _, _, _, sockaddr = next((i for i in infos if i[0] == prefer), infos[0])
    return family, sockaddr


async def serve(listen: tuple[str, int], target: tuple[str, int], stop: asyncio.Event | None = None,
                ready: "asyncio.Future | None" = None, stats_every: float = STATS_EVERY,
                max_size: int = MAX_SIZE, resolve_every: float = RESOLVE_EVERY, groups: Sequence[str] = (),
                iface: str | None = None, sender: bool = False, label: str = "UDP",
                own_ports: set[int] | None = None) -> Relay:
    """Run until ``stop`` is set. ``ready`` (tests) receives the bound listen address (of the first socket).
    With ``groups`` the relay joins each multicast group on ``iface`` at the port of ``listen`` and only receives."""
    loop = asyncio.get_running_loop()
    stop = stop or asyncio.Event()
    relay = Relay(target, max_size, sender)
    if own_ports is not None:
        relay.own_ports = own_ports
    rxs: list[asyncio.DatagramTransport] = []

    def close_all() -> None:
        for t in rxs:
            t.close()

    try:
        if groups:
            for g in groups:
                try:
                    sock = multicast_socket(g, listen[1], iface)
                except OSError as e:
                    if len(groups) > 1 and ipaddress.ip_address(g).version == 6:
                        log.warning("IPv6 group %s not joined: %s", g, e.strerror or e)  # a host without IPv6
                        continue
                    raise
                rxs.append((await loop.create_datagram_endpoint(lambda: relay, sock=sock))[0])
            if not rxs:
                raise OSError("no multicast group could be joined")
        else:
            rxs.append((await loop.create_datagram_endpoint(lambda: relay, local_addr=listen,
                                                            allow_broadcast=True))[0])
        rx = rxs[0]
        # a name such as localhost may resolve to ::1 first: take the listening socket's family if it can
        family, addr = await _resolve(loop, target, rx.get_extra_info("socket").family)
        if _is_lan_destination(addr[0]):
            raise OSError(f"{target[0]} is a multicast or broadcast address: the relay never sends to the LAN")
    except BaseException:
        close_all()
        raise
    relay.target = addr
    try:
        tx, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, family=family,
            local_addr=("::" if family == socket.AF_INET6 else "0.0.0.0", 0))  # bound now: its port is known
    except BaseException:
        close_all()
        raise
    relay.attach(rx, tx, tx.get_extra_info("sockname")[1])
    relay.own_ports.add(relay._tx_port)
    bound = rx.get_extra_info("sockname")
    what = f"{label} {', '.join(groups)} port {listen[1]}" if groups else f"{label} {bound[0]}:{bound[1]}"
    log.info("relaying %s to %s:%s (%s), at most %d bytes%s", what, target[0], target[1], addr[0], max_size,
             ", sender prefixed" if sender else "")
    if ready is not None and not ready.done():
        ready.set_result(bound)
    last = (0, 0, 0)
    tick = min(stats_every, resolve_every)
    next_stats = loop.time() + stats_every
    try:
        while True:
            try:
                await asyncio.wait_for(stop.wait(), tick)
                break
            except asyncio.TimeoutError:
                pass
            try:  # a name (a Service, a DHCP host) may move: follow it, keep the old address on failure
                fam, new = await _resolve(loop, target, family)
                if fam == family and new != relay.target:
                    log.info("target %s now resolves to %s", target[0], new[0])
                    relay.target = new
            except OSError:
                pass
            if loop.time() >= next_stats:
                next_stats = loop.time() + stats_every
                now = (relay.forwarded, relay.dropped, relay.errors)
                if now != last:
                    log.info("%s", relay.summary())
                    last = now
    finally:
        close_all()
        tx.close()
        log.info("stopped (%s): %s", label, relay.summary())
    return relay


async def serve_rules(rules: Sequence[Rule], stop: asyncio.Event | None = None, **kw) -> list[Relay]:
    """Run every rule in one process until ``stop``; if one cannot start, all stop and the error is raised."""
    stop = stop or asyncio.Event()
    own: set[int] = set()  # a datagram from any rule's send port is dropped: two rules cannot ping-pong
    tasks = [asyncio.ensure_future(serve(r.listen, r.target, stop, max_size=r.max_size, groups=r.groups,
                                         iface=r.iface, sender=r.sender, label=r.label or "UDP", own_ports=own,
                                         **kw))
             for r in rules]
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_EXCEPTION)
            if any(t.exception() for t in done if not t.cancelled()):
                stop.set()
    finally:
        stop.set()
        res = await asyncio.gather(*tasks, return_exceptions=True)
    for r in res:
        if isinstance(r, BaseException):
            raise r
    return list(res)  # type: ignore[arg-type]


def _drop_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0 and os.environ.get("TTYWALL_NO_DROP", "").lower() not in (
            "1", "true", "yes"):
        from ttywall.entrypoint import drop_privileges

        drop_privileges()  # the relay needs no root: ports are above 1024 and it touches no file


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ttywall relay", description="Forward datagrams unchanged; nothing is parsed.")
    sub = p.add_subparsers(dest="kind", required=True)
    u = sub.add_parser("udp", help="forward UDP datagrams (for example the weather hub's broadcasts)")
    u.add_argument("--listen", default="0.0.0.0:50222", help="address to receive on (default 0.0.0.0:50222)")
    u.add_argument("--to", required=True, help="address to send each datagram to, host:port")
    u.add_argument("--max-size", type=int, default=MAX_SIZE,
                   help=f"drop datagrams larger than this many bytes (default {MAX_SIZE}, 1-65535)")
    f = sub.add_parser("forward", help="several forwards in one process, with multicast (mDNS, SSDP)")
    f.add_argument("--forward", "-f", action="append", default=[], metavar="SOURCE>host:port[,opt=val]",
                   help="SOURCE is udp:[HOST:]PORT, mdns, ssdp or mcast:GROUP:PORT; options iface=, sender=1, "
                        "max-size=; repeat the flag, or set TTYWALL_RELAY_FORWARDS (rules separated by ; or newline)")
    f.add_argument("--iface", default=os.environ.get("TTYWALL_RELAY_IFACE") or None,
                   help="interface (name) to join multicast groups on, default for every rule "
                        "(env TTYWALL_RELAY_IFACE)")
    f.add_argument("--max-size", type=int, default=MAX_SIZE, help=f"default size cap (default {MAX_SIZE})")
    args = p.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if not 0 < args.max_size < 65536:
            raise ValueError(f"--max-size out of range: {args.max_size}")
        if args.kind == "udp":
            rules = [Rule(target=parse_addr(args.to, "127.0.0.1"), listen=parse_addr(args.listen),
                          max_size=args.max_size)]
        else:
            texts = list(args.forward)
            for chunk in os.environ.get("TTYWALL_RELAY_FORWARDS", "").replace("\n", ";").split(";"):
                if chunk.strip():
                    texts.append(chunk.strip())
            if not texts:
                raise ValueError("no forward given (--forward or TTYWALL_RELAY_FORWARDS)")
            rules = [parse_forward(t, args.iface, args.max_size) for t in texts]
    except ValueError as e:
        print(f"ttywall relay: {e}", file=sys.stderr)
        return 2
    _drop_root()

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await serve_rules(rules, stop)

    try:
        asyncio.run(run())
    except OSError as e:  # port in use, unknown name, no permission
        print(f"ttywall relay: {e.strerror or e}", file=sys.stderr)
        return 1
    return 0
