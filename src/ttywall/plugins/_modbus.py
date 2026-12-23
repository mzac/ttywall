"""Minimal Modbus TCP client that can only read (the energy sources; standard library only).

The single request it can build is function code 3, "read holding registers": the function code is not a parameter,
so no write request (5, 6, 15, 16, 22, 23) can be sent through this module."""

from __future__ import annotations

import asyncio
import struct

READ_HOLDING = 3
MAX_COUNT = 125


def request(tid: int, unit: int, address: int, count: int) -> bytes:
    """The frame of one "read holding registers" request."""
    if not (0 <= unit <= 255 and 0 <= address <= 0xFFFF and 1 <= count <= MAX_COUNT):
        raise ValueError("Modbus request out of range")
    return struct.pack(">HHHBBHH", tid & 0xFFFF, 0, 6, unit, READ_HOLDING, address, count)


class ModbusException(ValueError):
    """The device's own refusal (code 2: the registers do not exist); the connection stays usable."""

    def __init__(self, code: int) -> None:
        super().__init__(f"the device answered Modbus exception {code} (check the unit id)")
        self.code = code


class ModbusReader:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, unit: int, timeout: float) -> None:
        self._r, self._w, self._unit, self._timeout = reader, writer, unit, timeout
        self._tid = 0

    async def read(self, address: int, count: int) -> list[int]:
        """``count`` registers from ``address`` as unsigned 16-bit numbers."""
        self._tid = (self._tid + 1) & 0xFFFF
        self._w.write(request(self._tid, self._unit, address, count))
        await asyncio.wait_for(self._w.drain(), self._timeout)
        tid, proto, length, unit = struct.unpack(">HHHB", await self._exactly(7))
        if tid != self._tid or proto != 0 or unit != self._unit or not 2 <= length <= 253:
            raise ValueError("the device sent an answer that is not Modbus TCP")
        pdu = await self._exactly(length - 1)
        if pdu[0] == READ_HOLDING | 0x80 and len(pdu) >= 2:
            raise ModbusException(pdu[1])
        if pdu[0] != READ_HOLDING or len(pdu) != 2 + 2 * count or pdu[1] != 2 * count:
            raise ValueError("the device sent an unexpected Modbus answer")
        return list(struct.unpack(f">{count}H", pdu[2:]))

    async def _exactly(self, n: int) -> bytes:
        try:
            return await asyncio.wait_for(self._r.readexactly(n), self._timeout)
        except asyncio.IncompleteReadError:
            raise ConnectionError("the device closed the Modbus connection") from None
