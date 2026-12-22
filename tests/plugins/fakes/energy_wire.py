"""Fake P1 bridge (DSMR telegrams over TCP) and fake Victron GX (Modbus TCP), synthetic data. Both keep every byte
the client sends: a read-only plugin sends nothing to the bridge and only "read holding registers" to the GX."""

from __future__ import annotations

import asyncio
import struct


def crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class _Tcp:
    def __init__(self) -> None:
        self.received = bytearray()
        self.connections = 0
        self.port = 0
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            for t in self._tasks:
                t.cancel()
            await self._server.wait_closed()
            self._server = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._tasks.add(asyncio.current_task())  # type: ignore[arg-type]
        try:
            await self.serve(reader, writer)
        except (ConnectionError, asyncio.CancelledError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raise NotImplementedError


class FakeP1(_Tcp):
    @property
    def violations(self) -> list[bytes]:
        return [bytes(self.received)] if self.received else []  # nothing at all may be sent to the meter

    def __init__(self) -> None:
        super().__init__()
        self.stamp = "261222120000W"
        self.used_kw, self.returned_kw = 0.45, 0.0
        self.imp, self.exp = [1000.0, 2000.0], [300.0, 500.0]
        self.bad_crc = False
        self.no_crc = False
        self.raw: bytes | None = None
        self.close_early = False
        self.partial = True  # the first thing sent is the tail of a telegram

    def telegram(self) -> bytes:
        lines = ["/XYZ5\\synthetic-meter", "", "1-3:0.2.8(50)", f"0-0:1.0.0({self.stamp})",
                 "0-0:96.1.1(53594E544845544943303031)",
                 f"1-0:1.8.1({self.imp[0]:010.3f}*kWh)", f"1-0:1.8.2({self.imp[1]:010.3f}*kWh)",
                 f"1-0:2.8.1({self.exp[0]:010.3f}*kWh)", f"1-0:2.8.2({self.exp[1]:010.3f}*kWh)",
                 f"1-0:1.7.0({self.used_kw:06.3f}*kW)", f"1-0:2.7.0({self.returned_kw:06.3f}*kW)", "!"]
        body = "\r\n".join(lines).encode()
        if self.no_crc:
            return body + b"\r\n"
        return body + f"{crc16(body) ^ int(self.bad_crc):04X}\r\n".encode()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def listen() -> None:
            while data := await reader.read(1024):
                self.received += data

        task = asyncio.ensure_future(listen())
        try:
            if self.close_early:
                return
            if self.partial:
                writer.write(self.telegram()[60:])
            for _ in range(5):
                out = self.raw if self.raw is not None else self.telegram()
                for i in range(0, len(out), 50):
                    writer.write(out[i:i + 50])
                    await writer.drain()
                await asyncio.sleep(0.01)
            await asyncio.wait_for(task, 2)  # until the client closes
        except asyncio.TimeoutError:
            pass
        finally:
            task.cancel()


class FakeGx(_Tcp):
    @property
    def violations(self) -> list[bytes]:
        return [f for f in self.frames if f[7] != 3]  # anything but "read holding registers"

    def __init__(self) -> None:
        super().__init__()
        self.regs = {a: 0 for a in [*range(808, 827), *range(840, 851)]}
        self.frames: list[bytes] = []
        self.exception = 0
        self.raw: bytes | None = None
        self.set(pv_ac=1200, pv_dc=800, load=900, grid=-600, battery=500, soc=64)
        self.regs[826] = 1

    def set(self, **kw: int) -> None:
        for key, v in kw.items():
            if key == "pv_ac":
                self.regs.update({808: 0, 809: 0, 810: 0, 811: v // 2, 812: v - v // 2})
            elif key == "pv_dc":
                self.regs[850] = v
            elif key == "load":
                self.regs.update({817: v, 818: 0, 819: 0})
            elif key == "grid":
                self.regs.update({820: v & 0xFFFF, 821: 0, 822: 0})
            elif key == "battery":
                self.regs[842] = v & 0xFFFF
                self.regs[840] = 524
            elif key == "soc":
                self.regs[843] = v

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            head = await reader.readexactly(7)
            tid, _, length, unit = struct.unpack(">HHHB", head)
            pdu = await reader.readexactly(length - 1)
            self.received += head + pdu
            self.frames.append(head + pdu)
            if self.raw is not None:
                writer.write(self.raw)
                return
            code = pdu[0]
            if code != 3 or self.exception or unit != 100:
                out = bytes([code | 0x80, self.exception or (1 if code != 3 else 10)])
            else:
                addr, count = struct.unpack(">HH", pdu[1:5])
                out = struct.pack(f">BB{count}H", 3, 2 * count, *(self.regs[a] for a in range(addr, addr + count)))
            writer.write(struct.pack(">HHHB", tid, 0, len(out) + 1, unit) + out)
            await writer.drain()
