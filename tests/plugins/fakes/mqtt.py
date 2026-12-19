"""A fake MQTT 3.1.1 broker (synthetic data). It answers CONNECT, SUBSCRIBE and PINGREQ; a client packet other than
those (or PUBACK/DISCONNECT) is a violation, so a PUBLISH from the plugin under test is caught."""

from __future__ import annotations

import asyncio
import ssl

from ttywall.plugins._mqtt import _str, _varint, packet, topic_matches

ALLOWED = {1, 8, 12, 4, 14}


class FakeMqtt:
    def __init__(self, user: str | None = None, password: str = "synthetic-mqtt-pw-0001", deny: tuple[str, ...] = ()) -> None:
        self.user, self.password, self.deny = user, password, deny
        self.retained: dict[str, bytes] = {}
        self.subs: list[tuple[asyncio.StreamWriter, list[str]]] = []
        self.packets: list[int] = []
        self.violations: list[str] = []
        self.logins: list[tuple[str | None, str | None]] = []
        self.refuse_code = 0
        self.wq: dict[int, int] = {}      # id(writer) -> QoS requested in its SUBSCRIBE
        self.requested: list[int] = []    # every QoS byte seen in a SUBSCRIBE
        self._pid = 0
        self.sent_pids: list[int] = []    # packet ids of QoS 1 deliveries
        self.acked: list[int] = []        # packet ids the client answered with PUBACK
        self.garbage = False
        self.server: asyncio.AbstractServer | None = None
        self.host, self.port = "127.0.0.1", 0

    async def start(self, tls: ssl.SSLContext | None = None) -> None:
        """Listen on an ephemeral port; ``tls`` makes it a TLS listener (the tests make a throwaway certificate)."""
        self.server = await asyncio.start_server(self._client, self.host, 0, ssl=tls)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w, _ in self.subs:
            w.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    def _pub(self, topic: str, payload: bytes, retain: bool = False, qos: int = 0) -> bytes:
        if not qos:
            return packet(3, 1 if retain else 0, _str(topic) + payload)
        self._pid = self._pid % 65535 + 1
        self.sent_pids.append(self._pid)
        return packet(3, (1 if retain else 0) | (qos << 1), _str(topic) + self._pid.to_bytes(2, "big") + payload)

    async def publish(self, topic: str, payload: bytes | str, retain: bool = False) -> None:
        """The test (acting as a device) publishes to every matching subscription."""
        data = payload.encode() if isinstance(payload, str) else payload
        if retain:
            if data:
                self.retained[topic] = data
            else:
                self.retained.pop(topic, None)
        for w, filters in list(self.subs):
            if any(topic_matches(f, topic) for f in filters):
                w.write(self._pub(topic, data, qos=self.wq.get(id(w), 0)))
                await w.drain()

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            while True:
                b0 = (await r.readexactly(1))[0]
                n, shift = 0, 0
                while True:
                    c = (await r.readexactly(1))[0]
                    n |= (c & 0x7F) << shift
                    shift += 7
                    if not c & 0x80:
                        break
                body = await r.readexactly(n) if n else b""
                t = b0 >> 4
                self.packets.append(t)
                if t not in ALLOWED:
                    self.violations.append(f"packet type {t}")
                if t == 1:
                    code = self.refuse_code
                    pos = 2 + int.from_bytes(body[:2], "big") + 4
                    flags = body[pos - 3]
                    pos += 2 + int.from_bytes(body[pos:pos + 2], "big")   # client id
                    user = pw = None
                    if flags & 0x80:
                        ln = int.from_bytes(body[pos:pos + 2], "big")
                        user, pos = body[pos + 2:pos + 2 + ln].decode(), pos + 2 + ln
                    if flags & 0x40:
                        ln = int.from_bytes(body[pos:pos + 2], "big")
                        pw = body[pos + 2:pos + 2 + ln].decode()
                    self.logins.append((user, pw))
                    if self.user is not None and (user, pw) != (self.user, self.password):
                        code = 4
                    w.write(packet(2, 0, bytes([0, code])))
                    if code:
                        await w.drain()
                        w.close()
                        return
                elif t == 8:
                    pid = body[:2]
                    pos, filters, codes = 2, [], bytearray()
                    while pos < len(body):
                        ln = int.from_bytes(body[pos:pos + 2], "big")
                        f = body[pos + 2:pos + 2 + ln].decode()
                        q = body[pos + 2 + ln]
                        pos += 2 + ln + 1
                        self.requested.append(q)
                        if f in self.deny:
                            codes.append(0x80)
                        else:
                            filters.append(f)
                            codes.append(min(q, 1))
                            self.wq[id(w)] = min(q, 1)
                    w.write(packet(9, 0, pid + bytes(codes)))
                    for topic, data in list(self.retained.items()):
                        if any(topic_matches(f, topic) for f in filters):
                            w.write(self._pub(topic, data, True, self.wq.get(id(w), 0)))
                    if self.garbage:
                        w.write(b"\xf0\xff\xff\xff\xff\xff")
                    self.subs.append((w, filters))
                elif t == 4:
                    self.acked.append(int.from_bytes(body[:2], "big"))
                elif t == 12:
                    w.write(packet(13, 0))
                elif t == 14:
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.subs = [(x, f) for x, f in self.subs if x is not w]
            w.close()
