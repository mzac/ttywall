"""A fake SBS-1 / BaseStation server (TCP, the lines of port 30003) with synthetic aircraft around 0/0.
Everything is made up: hex ids ``A0xxxx``, callsigns ``TST...``. It only sends; anything a client writes is recorded
(tests assert the plugin writes nothing)."""

from __future__ import annotations

import asyncio


def msg(t: int, hx: str, *, flight="", alt="", gs="", trk="", lat="", lon="", vs="", sq="", emerg="", ground="") -> str:
    f = ["MSG", str(t), "1", "1", hx, "1", "2030/01/02", "03:04:05.000", "2030/01/02", "03:04:05.000", flight, str(alt),
         str(gs), str(trk), str(lat), str(lon), str(vs), str(sq), "", str(emerg), "", str(ground)]
    return ",".join(f)


def traffic(hx="A00001", flight="TST123", lat=0.10, lon=-0.20, alt=35000) -> list[str]:
    return [msg(1, hx, flight=flight), msg(3, hx, alt=alt, lat=lat, lon=lon), msg(4, hx, gs=450.0, trk=90.0, vs=64),
            msg(6, hx, alt=alt, sq=1200, emerg=0, ground=0)]


class FakeSbs:
    def __init__(self) -> None:
        self.server: asyncio.base_events.Server | None = None
        self.port = 0
        self.writers: list[asyncio.StreamWriter] = []
        self.received = b""
        self.connections = 0
        self.on_connect: list[bytes] = []

    async def start(self, port: int = 0) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(w)
        for chunk in self.on_connect:
            w.write(chunk)
        await w.drain()
        try:
            while data := await r.read(1024):
                self.received += data
        except ConnectionError:
            pass

    async def send(self, *lines: str, raw: bytes | None = None) -> None:
        data = raw if raw is not None else "".join(l + "\r\n" for l in lines).encode()
        for w in list(self.writers):
            w.write(data)
            await w.drain()

    async def drop(self) -> None:
        for w in self.writers:
            w.close()
        self.writers.clear()

    async def stop(self) -> None:
        await self.drop()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
