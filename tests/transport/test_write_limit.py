from __future__ import annotations

import asyncio
from types import SimpleNamespace

from ttywall.transport import displayws


class _Ws:
    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.sent: list[int] = []

    async def send_bytes(self, data: bytes) -> None:
        await self.gate.wait()
        self.sent.append(len(data))

    async def close(self, **kw) -> None:
        pass


def test_pictures_do_not_count_against_the_text_limit():
    async def go():
        ws = _Ws()
        s = displayws.DisplaySession(SimpleNamespace(), ws, SimpleNamespace(id="d1"), "h", "a", False)
        w = asyncio.ensure_future(s._writer())
        for _ in range(3):
            s.send_frame("P", b"x" * 300_000, check=False)
        await asyncio.sleep(0)
        s.send_frame("H", b"")  # heartbeat while the pictures are still on their way
        s.send_data(b"hello")
        assert s.close_code is None
        assert s.queued > displayws.WRITE_BUFFER_LIMIT  # the pump still sees a busy queue
        ws.gate.set()
        await asyncio.sleep(0.05)
        assert s.queued == 0 and s.queued_text == 0
        w.cancel()
        # text alone over the limit still closes
        s2 = displayws.DisplaySession(SimpleNamespace(), _Ws(), SimpleNamespace(id="d2"), "h", "a", False)
        s2.send_data(b"y" * (displayws.WRITE_BUFFER_LIMIT + 10))
        assert s2.close_code == displayws.CLOSE_OVERLOAD
        await asyncio.sleep(0.01)

    asyncio.run(go())
