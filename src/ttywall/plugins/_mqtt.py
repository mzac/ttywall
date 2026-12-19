"""A minimal, subscribe-only MQTT 3.1.1 client for the ``mqtt_topic`` plugin (docs/plugins/mqtt_topic.md).

Read-only by construction: the only packets this module ever sends are CONNECT, SUBSCRIBE, PINGREQ, PUBACK (for a
QoS 1 message a broker delivers) and DISCONNECT. There is no function that sends a PUBLISH. Subscriptions ask for
QoS 0 (at most once) or QoS 1 (at least once, answered with PUBACK, which is protocol, not a publish); QoS 2 is
never requested. MQTT 5 is not implemented (3.1.1 is understood by every broker).
"""

from __future__ import annotations

import asyncio
import itertools
import ssl
from typing import Any

MAX_PACKET = 262144        # a bigger message is read and dropped (its topic is reported, not its payload)
MAX_FILTERS = 50
CONNACK_AUTH = {4: "bad user name or password", 5: "not authorised"}
CONNACK_TEXT = {1: "unacceptable protocol level", 2: "client identifier rejected", 3: "broker unavailable"}

# packet types (high nibble of the first byte)
CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, PINGREQ, PINGRESP, DISCONNECT = 1, 2, 3, 4, 8, 9, 12, 13, 14


class MqttError(ConnectionError):
    pass


class MqttAuthError(MqttError):
    """The broker refused the credentials or the client (CONNACK 4 or 5)."""


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _str(s: str) -> bytes:
    b = s.encode("utf-8")
    if len(b) > 65535:
        raise ValueError("string too long for MQTT")
    return len(b).to_bytes(2, "big") + b


def packet(ptype: int, flags: int, body: bytes = b"") -> bytes:
    return bytes([(ptype << 4) | flags]) + _varint(len(body)) + body


def valid_filter(f: str) -> bool:
    """A topic filter as the standard defines it: non-empty, no NUL, ``#`` only as the whole last level, ``+`` only as
    a whole level."""
    if not f or "\0" in f or len(f.encode("utf-8")) > 1024:
        return False
    levels = f.split("/")
    for i, lv in enumerate(levels):
        if "#" in lv and (lv != "#" or i != len(levels) - 1):
            return False
        if "+" in lv and lv != "+":
            return False
    return True


def topic_matches(flt: str, topic: str) -> bool:
    fl, tl = flt.split("/"), topic.split("/")
    for i, lv in enumerate(fl):
        if lv == "#":
            return not (i == 0 and tl[0].startswith("$"))
        if i >= len(tl):
            return False
        if lv == "+":
            if i == 0 and tl[0].startswith("$"):
                return False
            continue
        if lv != tl[i]:
            return False
    return len(fl) == len(tl)


class Subscriber:
    """One connection: ``await connect()``, ``await subscribe(filters)``, then ``await next(timeout)`` for
    ``(topic, payload, retained)`` tuples. ``close()`` when done."""

    def __init__(self, host: str, port: int, *, client_id: str, username: str | None = None,
                 password: str | None = None, tls: ssl.SSLContext | None = None, keepalive: int = 30,
                 timeout: float = 10.0, qos: int = 0) -> None:
        if qos not in (0, 1):
            raise ValueError("qos is 0 or 1")
        self.qos = qos
        self.host, self.port, self.client_id = host, port, client_id
        self.username, self.password, self.tls = username, password, tls
        self.keepalive, self.timeout = keepalive, timeout
        self._r: asyncio.StreamReader | None = None
        self._w: asyncio.StreamWriter | None = None
        self._rx: asyncio.Queue[Any] = asyncio.Queue()
        self._reader_task: asyncio.Task | None = None
        self._ids = itertools.count(1)
        self._last_rx = 0.0
        self._last_tx = 0.0
        self.dropped = 0      # messages too big to keep
        self.sent: list[int] = []   # packet types sent (the tests check there is no PUBLISH)

    # -- wire

    def _send(self, data: bytes) -> None:
        assert self._w is not None
        self.sent.append(data[0] >> 4)
        self._w.write(data)
        self._last_tx = asyncio.get_running_loop().time()

    async def _read_packet(self) -> tuple[int, int, bytes | None]:
        """(type, flags, body); body None when it was too big (read and thrown away)."""
        assert self._r is not None
        b0 = (await self._r.readexactly(1))[0]
        n, shift = 0, 0
        for _ in range(4):
            c = (await self._r.readexactly(1))[0]
            n |= (c & 0x7F) << shift
            if not c & 0x80:
                break
            shift += 7
        else:
            raise MqttError("malformed packet length")
        if n > MAX_PACKET:
            left = n
            if b0 >> 4 == PUBLISH and (b0 >> 1) & 3 == 1:
                # a QoS 1 message too big to keep still needs its PUBACK, or it stays in the broker's in-flight
                # window (Mosquitto stops delivering after 20 of them): read topic + packet id, then drop the rest
                tlen = int.from_bytes(await self._r.readexactly(2), "big")
                await self._r.readexactly(tlen)
                pid = await self._r.readexactly(2)
                left -= 4 + tlen
                self._send(packet(PUBACK, 0, pid))
            while left:
                left -= len(await self._r.readexactly(min(left, 65536)))
            return b0 >> 4, b0 & 15, None
        return b0 >> 4, b0 & 15, await self._r.readexactly(n) if n else b""

    async def _read_loop(self) -> None:
        try:
            while True:
                t, flags, body = await self._read_packet()
                self._last_rx = asyncio.get_running_loop().time()
                if t == PUBLISH:
                    self._publish_in(flags, body)
                elif t in (PINGRESP, PUBACK):
                    continue
                else:
                    self._rx.put_nowait((t, body))
        except asyncio.CancelledError:
            raise
        except asyncio.IncompleteReadError:
            self._rx.put_nowait(MqttError("the broker closed the connection"))
        except (OSError, ssl.SSLError) as e:
            self._rx.put_nowait(MqttError(f"connection lost ({type(e).__name__})"))
        except MqttError as e:
            self._rx.put_nowait(e)

    def _publish_in(self, flags: int, body: bytes | None) -> None:
        if body is None:
            self.dropped += 1
            return
        if len(body) < 2:
            self._rx.put_nowait(MqttError("malformed PUBLISH"))
            return
        tlen = int.from_bytes(body[:2], "big")
        if len(body) < 2 + tlen:
            self._rx.put_nowait(MqttError("malformed PUBLISH"))
            return
        topic = body[2:2 + tlen].decode("utf-8", "replace")
        pos = 2 + tlen
        qos = (flags >> 1) & 3
        if qos:
            if len(body) < pos + 2:
                self._rx.put_nowait(MqttError("malformed PUBLISH"))
                return
            if qos == 1:
                self._send(packet(PUBACK, 0, body[pos:pos + 2]))
            pos += 2
        self._rx.put_nowait(("msg", topic, body[pos:], bool(flags & 1)))

    # -- API

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self._r, self._w = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, ssl=self.tls,
                                        server_hostname=self.host if self.tls else None), self.timeout)
        except asyncio.TimeoutError:
            raise MqttError(f"timeout connecting to {self.host}:{self.port}") from None
        except ssl.SSLCertVerificationError:
            raise MqttError(f"the broker's certificate is not trusted ({self.host}:{self.port})") from None
        except (OSError, ssl.SSLError) as e:
            raise MqttError(f"cannot connect to {self.host}:{self.port} ({type(e).__name__})") from None
        flags = 0x02 | (0x80 if self.username else 0) | (0x40 if self.username and self.password else 0)
        body = _str("MQTT") + bytes([4, flags]) + self.keepalive.to_bytes(2, "big") + _str(self.client_id)
        if self.username:
            body += _str(self.username) + (_str(self.password) if self.password else b"")
        self._last_rx = self._last_tx = loop.time()
        self._send(packet(CONNECT, 0, body))
        self._reader_task = loop.create_task(self._read_loop())
        t, body_in = await self._expect(CONNACK)
        if body_in is None or len(body_in) != 2:
            raise MqttError("malformed CONNACK")
        code = body_in[1]
        if code in CONNACK_AUTH:
            raise MqttAuthError(f"the broker refused the login ({CONNACK_AUTH[code]})")
        if code:
            raise MqttError(f"the broker refused the connection ({CONNACK_TEXT.get(code, 'code ' + str(code))})")

    async def _expect(self, ptype: int) -> tuple[int, bytes | None]:
        end = asyncio.get_running_loop().time() + self.timeout
        while True:
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                raise MqttError("timeout waiting for the broker")
            try:
                item = await asyncio.wait_for(self._rx.get(), left)
            except asyncio.TimeoutError:
                raise MqttError("timeout waiting for the broker") from None
            if isinstance(item, Exception):
                raise item
            if item[0] == "msg":
                self._rx.put_nowait(item)   # a message that arrived before the SUBACK: keep it for next()
                await asyncio.sleep(0)
                continue
            if item[0] == ptype:
                return item
            raise MqttError("unexpected packet from the broker")

    async def subscribe(self, filters: list[str]) -> list[str]:
        """Subscribe (at the QoS given to the constructor). Returns the filters the broker refused (an ACL, usually)."""
        if not filters or len(filters) > MAX_FILTERS:
            raise ValueError("between 1 and %d topic filters" % MAX_FILTERS)
        pid = next(self._ids) & 0xFFFF or 1
        body = pid.to_bytes(2, "big") + b"".join(_str(f) + bytes([self.qos]) for f in filters)
        self._send(packet(SUBSCRIBE, 2, body))
        # messages may arrive before the SUBACK (retained ones): _expect keeps them queued in order
        held: list[Any] = []
        end = asyncio.get_running_loop().time() + self.timeout
        while True:
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                raise MqttError("timeout waiting for the broker")
            try:
                item = await asyncio.wait_for(self._rx.get(), left)
            except asyncio.TimeoutError:
                raise MqttError("timeout waiting for the broker") from None
            if isinstance(item, Exception):
                raise item
            if item[0] == "msg":
                held.append(item)
                continue
            if item[0] != SUBACK or item[1] is None or len(item[1]) != 2 + len(filters):
                raise MqttError("unexpected answer to the subscription")
            refused = [f for f, c in zip(filters, item[1][2:]) if c == 0x80]
            q: asyncio.Queue[Any] = asyncio.Queue()
            for it in held:
                q.put_nowait(it)
            while not self._rx.empty():
                q.put_nowait(self._rx.get_nowait())
            self._rx = q
            return refused

    async def next(self, timeout: float) -> tuple[str, bytes, bool] | None:
        """The next message, or None after ``timeout`` seconds without one. Keeps the connection alive (PINGREQ) and
        raises ``MqttError`` when it is lost or the broker is silent."""
        loop = asyncio.get_running_loop()
        end = loop.time() + max(0.0, timeout)
        while True:
            now = loop.time()
            if now - self._last_rx > self.keepalive * 1.5:
                raise MqttError("the broker has gone silent")
            if now - self._last_tx >= self.keepalive / 2:
                self._send(packet(PINGREQ, 0))
            wait = min(end - now, max(0.1, self._last_tx + self.keepalive / 2 - now))
            try:
                item = await asyncio.wait_for(self._rx.get(), max(0.0, wait))
            except asyncio.TimeoutError:
                if loop.time() >= end:
                    return None
                continue
            if isinstance(item, Exception):
                raise item
            if item[0] == "msg":
                return item[1], item[2], item[3]

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
            self._reader_task = None
        if self._w is not None:
            try:
                self._send(packet(DISCONNECT, 0))
                await asyncio.wait_for(self._w.drain(), 1.0)
            except Exception:  # noqa: BLE001 closing: nothing to report
                pass
            self._w.close()
            self._w = None
