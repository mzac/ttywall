"""Synthetic AIVDM sentences (encoded here, MMSIs begin with 199, positions around latitude 0, longitude 0), a fake
TCP NMEA server that records anything a reader sends to it (it must be nothing) and a UDP sender."""

from __future__ import annotations

import asyncio
import socket

KM_PER_DEG = 111.195


def degrees(nm: float) -> float:
    return nm * 1.852 / KM_PER_DEG


class Payload:
    def __init__(self, kind: int, mmsi: int) -> None:
        self.bits = ""
        self.u(kind, 6).u(0, 2).u(mmsi, 30)

    def u(self, value: int, width: int) -> "Payload":
        self.bits += format(value & ((1 << width) - 1), f"0{width}b")
        return self

    def t(self, text: str, chars: int) -> "Payload":
        for c in text[:chars].upper().ljust(chars, "@"):
            self.u(ord(c) & 63, 6)
        return self


def armor(bits: str) -> tuple[str, int]:
    fill = -len(bits) % 6
    bits += "0" * fill
    out = []
    for i in range(0, len(bits), 6):
        v = int(bits[i:i + 6], 2)
        out.append(chr(v + 48 if v < 40 else v + 56))
    return "".join(out), fill


def sentence(body: str) -> str:
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"!{body}*{c:02X}"


def sentences(p: Payload, seq: int = 1, channel: str = "A", talker: str = "AIVDM", size: int = 56) -> list[str]:
    text, fill = armor(p.bits)
    parts = [text[i:i + size] for i in range(0, len(text), size)]
    n = len(parts)
    return [sentence(f"{talker},{n},{i},{seq if n > 1 else ''},{channel},{s},{fill if i == n else 0}")
            for i, s in enumerate(parts, 1)]


def _pos(p: Payload, e_nm: float | None, n_nm: float | None) -> Payload:
    lon = 181 if e_nm is None else degrees(e_nm)
    lat = 91 if n_nm is None else degrees(n_nm)
    return p.u(round(lon * 600000), 28).u(round(lat * 600000), 27)


def class_a(mmsi: int, e: float | None, n: float | None, speed: float | None = 0.0, course: float | None = None,
            heading: int | None = None, status: int = 0, kind: int = 1, **kw) -> list[str]:
    p = Payload(kind, mmsi).u(status, 4).u(128, 8).u(1023 if speed is None else round(speed * 10), 10).u(0, 1)
    _pos(p, e, n)
    p.u(3600 if course is None else round(course * 10), 12).u(511 if heading is None else heading, 9)
    return sentences(p.u(60, 6).u(0, 25), **kw)


def class_b(mmsi: int, e: float, n: float, speed: float = 0.0, course: float = 0.0, **kw) -> list[str]:
    p = Payload(18, mmsi).u(0, 8).u(round(speed * 10), 10).u(0, 1)
    _pos(p, e, n)
    return sentences(p.u(round(course * 10), 12).u(511, 9).u(0, 35), **kw)


def static(mmsi: int, name: str, callsign: str = "", ship_type: int = 70, destination: str = "",
           bow: int = 100, stern: int = 30, port: int = 10, starboard: int = 10,
           eta: tuple[int, int, int, int] = (12, 24, 6, 0), draught: float = 6.0, **kw) -> list[str]:
    p = Payload(5, mmsi).u(0, 2).u(9999991, 30).t(callsign, 7).t(name, 20).u(ship_type, 8)
    p.u(bow, 9).u(stern, 9).u(port, 6).u(starboard, 6).u(1, 4)
    p.u(eta[0], 4).u(eta[1], 5).u(eta[2], 5).u(eta[3], 6).u(round(draught * 10), 8).t(destination, 20).u(0, 2)
    return sentences(p, **kw)


def name_b(mmsi: int, name: str) -> list[str]:
    return sentences(Payload(24, mmsi).u(0, 2).t(name, 20).u(0, 8))


def type_b(mmsi: int, ship_type: int, callsign: str = "") -> list[str]:
    p = Payload(24, mmsi).u(1, 2).u(ship_type, 8).t("", 7).t(callsign, 7)
    return sentences(p.u(8, 9).u(4, 9).u(2, 6).u(2, 6).u(0, 6))


def safety(mmsi: int, text: str) -> list[str]:
    return sentences(Payload(14, mmsi).u(0, 2).t(text, len(text)))


def long_range(mmsi: int, e: float, n: float, speed: int = 10, course: int = 90, status: int = 0) -> list[str]:
    p = Payload(27, mmsi).u(0, 2).u(status, 4).u(round(degrees(e) * 600), 18).u(round(degrees(n) * 600), 17)
    return sentences(p.u(speed, 6).u(course, 9).u(0, 2))


def fleet() -> list[str]:
    """Six vessels around the observer at 0/0, as the AIS-catcher fake has them."""
    return [
        *static(199000001, "TEST CARGO 1", "TST1", destination="TESTPORT"),
        *class_a(199000001, 1.2, 0.4, 12.4, 88, 90),
        *static(199000002, "TEST TANKER 2", ship_type=80, bow=150, stern=33),
        *class_a(199000002, -3.0, 2.0, 0.1, status=1),
        *static(199000003, "TEST FERRY 3", ship_type=60, destination="NORTH PIER"),
        *class_a(199000003, 0.3, -0.5, 0.0, status=5),
        *name_b(199000004, "TEST YACHT 4"), *type_b(199000004, 37, "TSTY4"), *class_b(199000004, 0.8, 0.9, 5.5, 200),
        *name_b(199000005, "TEST SAIL 5"), *type_b(199000005, 36), *class_b(199000005, -0.6, -0.2, 4.0, 10),
        *static(199000006, "TEST FISHER 6", ship_type=30, bow=8, stern=4),
        *class_a(199000006, 4.0, -4.0, 2.5, status=7),
    ]


class FakeNmea:
    """A TCP server that sends lines to every reader and never expects a byte."""

    def __init__(self) -> None:
        self.received = b""
        self.connections = 0
        self.greeting: list[str] = []
        self.writers: set[asyncio.StreamWriter] = set()
        self.port = 0
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.add(writer)
        self._write(writer, self.greeting)
        try:
            while data := await reader.read(1024):
                self.received += data
        except ConnectionError:
            pass
        finally:
            self.writers.discard(writer)
            writer.close()

    @staticmethod
    def _write(writer: asyncio.StreamWriter, lines: list[str]) -> None:
        writer.write("".join(f"{line}\r\n" for line in lines).encode())

    def send(self, lines: list[str]) -> None:
        for w in self.writers:
            self._write(w, lines)

    def drop(self) -> None:
        for w in list(self.writers):
            w.close()

    async def stop(self) -> None:
        self.drop()
        if self.server is not None:
            self.server.close()
        await asyncio.sleep(0.02)
        assert self.received == b"", "the source wrote to the NMEA socket"


def send_udp(port: int, lines: list[str], source: str = "127.0.0.1") -> bytes:
    """One datagram per line; returns anything that came back (nothing must)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((source, 0))
        for line in lines:
            s.sendto(f"{line}\r\n".encode(), ("127.0.0.1", port))
        s.setblocking(False)
        try:
            return s.recv(100)
        except BlockingIOError:
            return b""


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
