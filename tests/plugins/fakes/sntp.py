"""A fake SNTP server on localhost UDP with synthetic timestamps (no real time source is ever contacted)."""

from __future__ import annotations

import asyncio
import struct
import time

from ttywall.plugins._sntp import PACKET, from_ntp, to_ntp


class FakeSntp(asyncio.DatagramProtocol):
    """Answers client packets. ``offset`` seconds ahead of the real clock, ``net`` seconds of round trip, ``process`` seconds between receive and transmit stamps, ``kiss`` a code (stratum 0), ``drop``
    never answers, ``garbage`` answers with a bad origin stamp."""

    def __init__(self, *, offset: float = 0.0, stratum: int = 2, refid: bytes = b"\xc0\x00\x02\x01", leap: int = 0,
                 net: float = 0.0, process: float = 0.0, kiss: str | None = None, drop: bool = False,
                 garbage: bool = False, root_delay: float = 0.001, root_dispersion: float = 0.002,
                 version: int = 4, no_time: bool = False) -> None:
        self.offset, self.stratum, self.refid, self.leap = offset, stratum, refid, leap
        self.net, self.process, self.kiss, self.drop, self.garbage = net, process, kiss, drop, garbage
        self.root_delay, self.root_dispersion, self.version, self.no_time = root_delay, root_dispersion, version, no_time
        self.requests: list[bytes] = []
        self.transport: asyncio.DatagramTransport | None = None
        self.port = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    async def start(self, host: str = "127.0.0.1") -> int:
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: self, local_addr=(host, 0))
        self.port = self.transport.get_extra_info("sockname")[1]  # type: ignore[union-attr]
        return self.port

    def stop(self) -> None:
        if self.transport:
            self.transport.close()

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        self.requests.append(data)
        if self.drop or len(data) < 48:
            return
        asyncio.get_running_loop().create_task(self._answer(data, addr))

    async def _answer(self, data: bytes, addr: tuple) -> None:
        mode = data[0] & 7
        assert mode == 3, "a client request has mode 3"          # read-only check: only client-mode queries
        org = struct.unpack("!Q", data[40:48])[0]
        await asyncio.sleep(self.net / 2)          # the network: half the round trip each way
        rx = time.time() + self.offset
        if self.process:
            await asyncio.sleep(self.process)      # the server's own time between receive and transmit
        tx = time.time() + self.offset
        await asyncio.sleep(self.net / 2)
        if self.kiss:
            pkt = PACKET.pack((0 << 6) | (4 << 3) | 4, 0, 4, 0, 0, 0, self.kiss.encode().ljust(4, b"\0"), 0, org, 0, 0)
        else:
            li = 3 if self.stratum >= 16 else self.leap
            pkt = PACKET.pack((li << 6) | (self.version << 3) | 4, self.stratum, 6, -20, int(self.root_delay * 65536),
                              int(self.root_dispersion * 65536), self.refid, to_ntp(rx - 5), 12345 if self.garbage else org,
                              0 if self.no_time else to_ntp(rx), 0 if self.no_time else to_ntp(tx))
        self.transport.sendto(pkt, addr)  # type: ignore[union-attr]
