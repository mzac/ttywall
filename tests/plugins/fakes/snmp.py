"""A fake SNMP agent on localhost UDP with a synthetic MIB: v2c and v3 (USM, MD5/SHA/SHA-2 + AES-128). Records the
PDU type of every request; ``writes`` lists anything that is not a read (must stay empty)."""

from __future__ import annotations

import asyncio
import os

from ttywall.plugins import _snmp as S


class FakeSnmp(asyncio.DatagramProtocol):
    def __init__(self, mib: dict[S.Oid, object] | None = None, *, community: str = "public", users: dict | None = None,
                 engine_id: bytes = b"\x80\x00\x1f\x88\x04fake", boots: int = 3, etime: int = 1000, drop: bool = False,
                 garbage: bool = False) -> None:
        # users: name -> (auth protocol, auth key text, priv key text or None)
        self.mib = dict(mib or {})
        self.community = community.encode()
        self.users = users or {}
        self.engine_id, self.boots, self.etime = engine_id, boots, etime
        self.drop, self.garbage = drop, garbage
        self.kinds: list[int] = []
        self.writes: list[int] = []
        self.violations = self.writes     # the name the plugin checklist looks for
        self.transport: asyncio.DatagramTransport | None = None
        self.port = 0
        self.sent = 0
        self.time_skew = 0   # added to the clock the agent compares with (forces notInTimeWindow once when != 0)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    async def start(self, host: str = "127.0.0.1") -> int:
        await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(host, 0))
        self.port = self.transport.get_extra_info("sockname")[1]  # type: ignore[union-attr]
        return self.port

    def stop(self) -> None:
        if self.transport:
            self.transport.close()

    # -- MIB

    def _sorted(self) -> list[S.Oid]:
        return sorted(self.mib)

    def _after(self, oid: S.Oid) -> tuple[S.Oid, object]:
        for o in self._sorted():
            if o > oid:
                return o, self.mib[o]
        return oid, S.END_OF_MIB

    def _answer(self, kind: int, nonrep: int, maxrep: int, oids: list[S.Oid]) -> list[tuple[S.Oid, object]]:
        if kind == S.GET:
            return [(o, self.mib[o] if o in self.mib else S.NO_SUCH_OBJECT) for o in oids]
        if kind == S.GETNEXT:
            return [self._after(o) for o in oids]
        out: list[tuple[S.Oid, object]] = []
        cur = oids[0]
        for _ in range(maxrep):
            cur, v = self._after(cur)
            out.append((cur, v))
            if v is S.END_OF_MIB:
                break
        return out

    @staticmethod
    def _enc_value(v: object) -> bytes:
        if v is S.END_OF_MIB:
            return b"\x82\x00"
        if v is S.NO_SUCH_OBJECT:
            return b"\x80\x00"
        if isinstance(v, S.Counter64):
            return S.tlv(0x46, int(v).to_bytes((int(v).bit_length() + 7) // 8 or 1, "big"))
        for cls, tag in ((S.Counter32, 0x41), (S.Gauge, 0x42), (S.TimeTicks, 0x43)):
            if isinstance(v, cls):
                return S.tlv(tag, int(v).to_bytes((int(v).bit_length() + 7) // 8 or 1, "big"))
        if isinstance(v, bool):
            raise TypeError
        if isinstance(v, int):
            return S.enc_int(v)
        if isinstance(v, bytes):
            return S.enc_str(v)
        if isinstance(v, str):
            return S.enc_str(v.encode())
        if isinstance(v, tuple):
            return S.enc_oid(v)
        raise TypeError(type(v))

    def _response_pdu(self, tag: int, rid: int, vbs: list[tuple[S.Oid, object]]) -> bytes:
        body = b"".join(S.tlv(0x30, S.enc_oid(o) + self._enc_value(v)) for o, v in vbs)
        return S.tlv(tag, S.enc_int(rid) + S.enc_int(0) + S.enc_int(0) + S.tlv(0x30, body))

    def _read(self, pdu_tag: int, pdu: bytes) -> bytes:
        self.kinds.append(pdu_tag)
        if pdu_tag not in S.READ_PDUS:
            self.writes.append(pdu_tag)
            return b""
        parts = S.seq_items(pdu)
        rid = S.dec_int(parts[0][1])
        a, b = S.dec_int(parts[1][1]), S.dec_int(parts[2][1])
        oids = [S.dec_oid(S.seq_items(vb)[0][1]) for _, vb in S.seq_items(parts[3][1])]
        return self._response_pdu(S.RESPONSE, rid, self._answer(pdu_tag, a, b, oids)) if oids else self._response_pdu(S.RESPONSE, rid, [])

    # -- datagrams

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if self.drop:
            return
        try:
            reply = self._handle(data)
        except Exception:
            reply = b""
        if reply and self.transport:
            self.sent += 1
            self.transport.sendto(b"\xff\xfe\x00" if self.garbage else reply, addr)

    def _handle(self, data: bytes) -> bytes:
        _, body, _ = S.read_tlv(data)
        parts = S.seq_items(body)
        ver = S.dec_int(parts[0][1])
        if ver == 1:
            if parts[1][1] != self.community:
                return b""
            tag, pdu = parts[2]
            out = self._read(tag, pdu)
            return S.tlv(0x30, S.enc_int(1) + S.enc_str(self.community) + out) if out else b""
        return self._handle_v3(data, parts)

    def _report(self, mid: int, oid: S.Oid, flags: int = 0) -> bytes:
        pdu = self._response_pdu(S.REPORT, 0, [(oid, S.Counter32(1))])
        sp = S.sec_params(self.engine_id, self.boots, self.etime, b"", b"", b"")
        return S.build_v3(mid, flags, sp, S.scoped_pdu(self.engine_id, b"", pdu))

    def _handle_v3(self, data: bytes, parts: list) -> bytes:
        hdr = S.seq_items(parts[1][1])
        mid = S.dec_int(hdr[0][1])
        flags = hdr[2][1][0]
        engine, boots, etime, user, authp, privp = S.parse_sec_params(parts[2][1])
        if not user or not engine:   # discovery
            return self._report(mid, S.STATS_UNKNOWN_ENGINE)
        u = self.users.get(user.decode())
        if u is None:
            return self._report(mid, S.STATS_UNKNOWN_USER)
        proto, apw, ppw = u
        if bool(flags & 2) != bool(ppw) or not flags & 1:
            return self._report(mid, S.STATS_UNSUPPORTED_LEVEL)
        akey = S.localize_key(proto, apw.encode(), self.engine_id)
        n = S.AUTH_PROTOCOLS[proto][1]
        blank = data.replace(authp, b"\0" * n, 1)
        if S.auth_digest(proto, akey, blank) != authp:
            return self._report(mid, S.STATS_WRONG_DIGEST)
        if boots != self.boots or abs(etime - (self.etime + self.time_skew)) > 150:
            return self._report(mid, S.STATS_NOT_IN_TIME)
        scoped = parts[3]
        if flags & 2:
            pkey = S.localize_key(proto, ppw.encode(), self.engine_id)
            plain = S.aes_crypt(pkey, boots, etime, privp, scoped[1], False)
            _, sbody, _ = S.read_tlv(plain)
        else:
            sbody = scoped[1]
        sp = S.seq_items(sbody)
        out = self._read(sp[2][0], sp[2][1])
        if not out:
            return b""
        rflags = 1 | (2 if ppw else 0)
        scoped_out = S.scoped_pdu(self.engine_id, b"", out)
        salt = b""
        if ppw:
            salt = os.urandom(8)
            scoped_out = S.enc_str(S.aes_crypt(pkey, self.boots, self.etime, salt, scoped_out, True))
        zeros = b"\0" * n
        msg = S.build_v3(mid, rflags, S.sec_params(self.engine_id, self.boots, self.etime, user, zeros, salt), scoped_out)
        return msg.replace(zeros, S.auth_digest(proto, akey, msg), 1)
