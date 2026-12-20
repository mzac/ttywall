"""``ttywall relay udp``: a stdlib UDP forwarder (docs/plugins/weatherflow.md, docs/docker.md).

Hub broadcasts (WeatherFlow Tempest, UDP 50222) do not reach a container on a Docker bridge network. This runs in
a second container with host networking, receives the datagrams and sends each one unchanged to a unicast address
(the ttywall container's published port). It never parses a packet, keeps nothing, and logs only counts.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import socket
import sys
from typing import Sequence

log = logging.getLogger("ttywall.relay")

MAX_SIZE = 8 * 1024    # default cap; a Tempest packet is well under 1 KiB (the source itself takes at most 4 KiB)
STATS_EVERY = 300.0  # seconds between the count lines
MAX_QUEUED = 256 * 1024  # bytes waiting to be sent before new datagrams are dropped
RESOLVE_EVERY = 60.0  # seconds between lookups of a target given as a name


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
    def __init__(self, target: tuple[str, int], max_size: int = MAX_SIZE) -> None:
        self.target = target
        self.max_size = max_size
        self.forwarded = 0
        self.dropped = 0
        self.errors = 0
        self._rx: asyncio.DatagramTransport | None = None
        self._tx: asyncio.DatagramTransport | None = None
        self._tx_port: int | None = None

    def attach(self, rx: asyncio.DatagramTransport | None, tx: asyncio.DatagramTransport,
               tx_port: int | None = None) -> None:
        self._rx, self._tx, self._tx_port = rx, tx, tx_port

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if not data or len(data) > self.max_size or self._tx is None:
            self.dropped += 1
            return
        if addr[1] == self._tx_port or self._tx.get_write_buffer_size() > MAX_QUEUED:
            self.dropped += 1  # our own packet came back (--to points at --listen), or the target is not keeping up
            return
        try:
            self._tx.sendto(data, self.target)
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
                max_size: int = MAX_SIZE, resolve_every: float = RESOLVE_EVERY) -> Relay:
    """Run until ``stop`` is set. ``ready`` (tests) receives the bound listen address."""
    loop = asyncio.get_running_loop()
    stop = stop or asyncio.Event()
    relay = Relay(target, max_size)
    rx, _ = await loop.create_datagram_endpoint(lambda: relay, local_addr=listen, allow_broadcast=True)
    try:  # a name such as localhost may resolve to ::1 first: take the listening socket's family if it can
        family, addr = await _resolve(loop, target, rx.get_extra_info("socket").family)
    except BaseException:
        rx.close()
        raise
    relay.target = addr
    try:
        tx, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, family=family,
            local_addr=("::" if family == socket.AF_INET6 else "0.0.0.0", 0))  # bound now: its port is known
    except BaseException:
        rx.close()
        raise
    relay.attach(rx, tx, tx.get_extra_info("sockname")[1])
    bound = rx.get_extra_info("sockname")
    log.info("relaying UDP %s:%s to %s:%s (%s), at most %d bytes", bound[0], bound[1], target[0], target[1],
             addr[0], max_size)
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
        rx.close()
        tx.close()
        log.info("stopped: %s", relay.summary())
    return relay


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
    args = p.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        listen, target = parse_addr(args.listen), parse_addr(args.to, "127.0.0.1")
        if not 0 < args.max_size < 65536:
            raise ValueError(f"--max-size out of range: {args.max_size}")
    except ValueError as e:
        print(f"ttywall relay: {e}", file=sys.stderr)
        return 2
    _drop_root()

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await serve(listen, target, stop, max_size=args.max_size)

    try:
        asyncio.run(run())
    except OSError as e:  # port in use, unknown name, no permission
        print(f"ttywall relay: {e.strerror or e}", file=sys.stderr)
        return 1
    return 0
