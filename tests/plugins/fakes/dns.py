"""A fake DNS resolver on a local UDP port (synthetic data). It answers A and AAAA questions only; anything else
(another opcode or query type) is recorded as a violation."""

from __future__ import annotations

import asyncio
import ipaddress
import struct
from typing import Any


def _read_name(data: bytes, pos: int) -> tuple[str, int]:
    labels = []
    while data[pos]:
        n = data[pos]
        labels.append(data[pos + 1:pos + 1 + n].decode())
        pos += 1 + n
    return ".".join(labels), pos + 1


class FakeDNS(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.records: dict[str, list[str]] = {"example.com": ["198.51.100.7"], "nas.example.net": ["192.0.2.10"]}
        self.rcode: dict[str, int] = {}  # name -> rcode to answer with
        self.drop: set[str] = set()  # names that get no answer ("*" = everything)
        self.delay = 0.0
        self.garbage = False
        self.wrong_id = False
        self.requests: list[tuple[str, int]] = []  # (name, qtype)
        self.violations: list[tuple[str, int]] = []
        self.transport: asyncio.DatagramTransport | None = None
        self.host, self.port = "127.0.0.1", 0

    @property
    def addr(self) -> str:
        return f"{self.host}:{self.port}"

    async def start(self, port: int = 0) -> str:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=(self.host, port))
        self.port = self.transport.get_extra_info("sockname")[1]
        return self.addr

    async def stop(self) -> None:
        if self.transport is not None:
            self.transport.close()
            self.transport = None

    def datagram_received(self, data: bytes, addr: Any) -> None:
        asyncio.get_running_loop().create_task(self._answer(data, addr))

    async def _answer(self, data: bytes, addr: Any) -> None:
        txid, flags, qd = struct.unpack("!HHH", data[:6])
        name, pos = _read_name(data, 12)
        qtype, _cls = struct.unpack("!HH", data[pos:pos + 4])
        self.requests.append((name, qtype))
        if (flags >> 11) & 0xF != 0 or qtype not in (1, 28) or qd != 1:
            self.violations.append((name, qtype))
        if name in self.drop or "*" in self.drop:
            return
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.transport is None:
            return
        if self.garbage:
            self.transport.sendto(b"\x01\x02\x03", addr)
            return
        rcode = self.rcode.get(name, 0 if name in self.records else 3)
        addrs = [ipaddress.ip_address(a) for a in self.records.get(name, []) if rcode == 0]
        addrs = [a for a in addrs if (a.version == 4) == (qtype == 1)]
        answers = b""
        for a in addrs:
            answers += b"\xc0\x0c" + struct.pack("!HHIH", qtype, 1, 60, len(a.packed)) + a.packed
        rid = txid ^ 0xFFFF if self.wrong_id else txid
        head = struct.pack("!HHHHHH", rid, 0x8180 | rcode, 1, len(addrs), 0, 0)
        self.transport.sendto(head + data[12:pos + 4] + answers, addr)
