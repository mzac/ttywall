"""SNMP client for the snmp plugin (docs/plugins/snmp.md): BER, SNMPv2c and SNMPv3 (USM), standard library plus
``cryptography`` (already a core dependency, for AES) only; no net-snmp binary, no pysnmp.

Read-only by construction: the only PDU types this module can build are GetRequest, GetNextRequest and GetBulkRequest
(no SetRequest, no trap, no inform); there is no code path that encodes a value into a request. The only place that
touches UDP sockets (like ``_sntp.py`` for NTP).

SNMPv3: user-based security model (RFC 3414) with HMAC-MD5-96, HMAC-SHA-96 and the SHA-2 family (RFC 7860) for
authentication and AES-128-CFB (RFC 3826) for privacy. DES is not offered (it is broken and not in ``cryptography``'s
default build). Engine discovery and time synchronisation are automatic and repeated when the agent reboots.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct
import time
from typing import Any, Callable, Iterable, Sequence

from ttywall.plugins._sntp import resolve

Oid = tuple[int, ...]

# PDU types: reads only. (There is deliberately no SetRequest constant.)
GET, GETNEXT, RESPONSE, GETBULK, REPORT = 0xA0, 0xA1, 0xA2, 0xA5, 0xA8
READ_PDUS = (GET, GETNEXT, GETBULK)

MAX_MESSAGE = 65507
MAX_DEPTH = 8
AUTH_PROTOCOLS: dict[str, tuple[Any, int]] = {   # name -> (hash, length of the truncated digest in the message)
    "md5": (hashlib.md5, 12), "sha": (hashlib.sha1, 12), "sha224": (hashlib.sha224, 16),
    "sha256": (hashlib.sha256, 24), "sha384": (hashlib.sha384, 32), "sha512": (hashlib.sha512, 48)}
PRIV_PROTOCOLS = ("aes",)

USM = (1, 3, 6, 1, 6, 3, 15, 1, 1)
STATS_UNSUPPORTED_LEVEL, STATS_NOT_IN_TIME, STATS_UNKNOWN_USER, STATS_UNKNOWN_ENGINE, STATS_WRONG_DIGEST, \
    STATS_DECRYPT = (USM + (n, 0) for n in range(1, 7))


class SnmpError(ValueError):
    """An answer that is malformed, or an agent error that is not an authentication problem."""


class SnmpAuthError(SnmpError):
    """The agent rejected the credentials (v3: unknown user, wrong digest, wrong security level, bad decryption)."""


class Counter32(int):
    bits = 32


class Counter64(int):
    bits = 64


class Gauge(int):
    pass


class TimeTicks(int):
    pass


class IpAddr(str):
    pass


class _Missing:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name

    def __bool__(self) -> bool:
        return False


NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB = _Missing("noSuchObject"), _Missing("noSuchInstance"), _Missing("endOfMibView")


# ---- BER -----------------------------------------------------------------------------------------------------------


def enc_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + enc_len(len(content)) + content


def enc_int(v: int) -> bytes:
    n = max(1, (v.bit_length() + 8) // 8) if v >= 0 else (( -v - 1).bit_length() + 8) // 8
    return tlv(0x02, v.to_bytes(n, "big", signed=True))


def enc_str(v: bytes) -> bytes:
    return tlv(0x04, v)


def enc_oid(oid: Sequence[int]) -> bytes:
    if len(oid) < 2 or oid[0] > 2 or (oid[0] < 2 and oid[1] > 39):
        raise ValueError("invalid object identifier")
    out = bytearray([oid[0] * 40 + oid[1]])
    for n in oid[2:]:
        if n < 0:
            raise ValueError("invalid object identifier")
        parts = [n & 0x7F]
        n >>= 7
        while n:
            parts.append(0x80 | (n & 0x7F))
            n >>= 7
        out += bytes(reversed(parts))
    return tlv(0x06, bytes(out))


def parse_oid(text: str) -> Oid:
    """``1.3.6.1.2.1.1.3.0`` (a leading dot is fine) -> tuple; ``ValueError`` for anything else."""
    parts = text.strip().lstrip(".").split(".")
    try:
        oid = tuple(int(p) for p in parts)
        enc_oid(oid)
    except ValueError:
        raise ValueError("an object identifier is dotted numbers, e.g. 1.3.6.1.2.1.1.3.0") from None
    return oid


def fmt_oid(oid: Iterable[int]) -> str:
    return ".".join(str(n) for n in oid)


def read_tlv(buf: bytes, pos: int = 0) -> tuple[int, bytes, int]:
    """(tag, content, next position); ``SnmpError`` on any truncation or an indefinite/oversized length."""
    if pos + 2 > len(buf):
        raise SnmpError("truncated message")
    tag, ln = buf[pos], buf[pos + 1]
    pos += 2
    if ln & 0x80:
        k = ln & 0x7F
        if k == 0 or k > 4 or pos + k > len(buf):
            raise SnmpError("bad length")
        ln = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    if pos + ln > len(buf):
        raise SnmpError("truncated message")
    return tag, buf[pos:pos + ln], pos + ln


def seq_items(content: bytes) -> list[tuple[int, bytes]]:
    out, pos = [], 0
    while pos < len(content):
        tag, val, pos = read_tlv(content, pos)
        out.append((tag, val))
    return out


def dec_int(content: bytes, signed: bool = True) -> int:
    if not content or len(content) > 9:
        raise SnmpError("bad integer")
    return int.from_bytes(content, "big", signed=signed)


def dec_oid(content: bytes) -> Oid:
    if not content:
        raise SnmpError("empty object identifier")
    out: list[int] = [min(content[0] // 40, 2), content[0] - 40 * min(content[0] // 40, 2)]
    n = 0
    for b in content[1:]:
        n = (n << 7) | (b & 0x7F)
        if n > 2 ** 64:
            raise SnmpError("object identifier too large")
        if not b & 0x80:
            out.append(n)
            n = 0
    if content[-1] & 0x80:
        raise SnmpError("truncated object identifier")
    return tuple(out)


def dec_value(tag: int, c: bytes) -> Any:
    if tag == 0x02:
        return dec_int(c)
    if tag == 0x04:
        return bytes(c)
    if tag == 0x05:
        return None
    if tag == 0x06:
        return dec_oid(c)
    if tag == 0x40:
        return IpAddr(".".join(str(b) for b in c)) if len(c) == 4 else IpAddr("")
    if tag == 0x41:
        return Counter32(dec_int(c, False))
    if tag == 0x42:
        return Gauge(dec_int(c, False))
    if tag == 0x43:
        return TimeTicks(dec_int(c, False))
    if tag == 0x44:
        return bytes(c)
    if tag == 0x46:
        return Counter64(dec_int(c, False))
    if tag == 0x80:
        return NO_SUCH_OBJECT
    if tag == 0x81:
        return NO_SUCH_INSTANCE
    if tag == 0x82:
        return END_OF_MIB
    raise SnmpError(f"unknown value type {tag:#x}")


def is_missing(v: Any) -> bool:
    return isinstance(v, _Missing)


# ---- USM keys and crypto ------------------------------------------------------------------------------------------------

_KEYS: dict[tuple[str, bytes, bytes], bytes] = {}


def localize_key(proto: str, password: bytes, engine_id: bytes) -> bytes:
    """RFC 3414 A.2: the password is hashed over one megabyte, then bound to the engine id."""
    ck = (proto, password, engine_id)
    if ck in _KEYS:
        return _KEYS[ck]
    if not password:
        raise ValueError("an empty key")
    h = AUTH_PROTOCOLS[proto][0]
    reps = (1048576 // len(password)) + 1
    ku = h((password * reps)[:1048576]).digest()
    key = h(ku + engine_id + ku).digest()
    if len(_KEYS) > 64:
        _KEYS.clear()
    _KEYS[ck] = key
    return key


def _aes(key: bytes, iv: bytes) -> Any:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
    try:   # newer cryptography moved CFB; the old location warns and goes away in 49
        from cryptography.hazmat.decrepit.ciphers.modes import CFB
    except ImportError:
        from cryptography.hazmat.primitives.ciphers.modes import CFB
    return Cipher(algorithms.AES(key), CFB(iv))


def aes_crypt(key: bytes, boots: int, time_: int, salt: bytes, data: bytes, encrypt: bool) -> bytes:
    iv = struct.pack("!II", boots & 0xFFFFFFFF, time_ & 0xFFFFFFFF) + salt
    c = _aes(key[:16], iv)
    op = c.encryptor() if encrypt else c.decryptor()
    return op.update(data) + op.finalize()


def auth_digest(proto: str, key: bytes, message: bytes) -> bytes:
    h, n = AUTH_PROTOCOLS[proto]
    return hmac.new(key, message, h).digest()[:n]


# ---- messages ------------------------------------------------------------------------------------------------------


def _varbinds_null(oids: Sequence[Oid]) -> bytes:
    return tlv(0x30, b"".join(tlv(0x30, enc_oid(o) + b"\x05\x00") for o in oids))


def build_pdu(kind: int, req_id: int, oids: Sequence[Oid], *, non_repeaters: int = 0, max_repetitions: int = 0) -> bytes:
    """A read request. ``kind`` must be GET, GETNEXT or GETBULK (anything else is refused)."""
    if kind not in READ_PDUS:
        raise ValueError("only read requests can be built")
    a, b = (non_repeaters, max_repetitions) if kind == GETBULK else (0, 0)
    return tlv(kind, enc_int(req_id) + enc_int(a) + enc_int(b) + _varbinds_null(oids))


def build_v2c(community: bytes, pdu: bytes) -> bytes:
    return tlv(0x30, enc_int(1) + enc_str(community) + pdu)


def parse_pdu(tag: int, content: bytes) -> tuple[int, int, int, list[tuple[Oid, Any]]]:
    """(request id, error status, error index / max repetitions, varbinds) of a response or report."""
    parts = seq_items(content)
    if len(parts) != 4 or parts[3][0] != 0x30 or any(t != 0x02 for t, _ in parts[:3]):
        raise SnmpError("malformed PDU")
    rid, err, idx = (dec_int(v) for _, v in parts[:3])
    vbs: list[tuple[Oid, Any]] = []
    for t, vb in seq_items(parts[3][1]):
        if t != 0x30:
            raise SnmpError("malformed variable binding")
        items = seq_items(vb)
        if len(items) != 2 or items[0][0] != 0x06:
            raise SnmpError("malformed variable binding")
        vbs.append((dec_oid(items[0][1]), dec_value(*items[1])))
    return rid, err, idx, vbs


def parse_v2c(data: bytes) -> tuple[bytes, int, tuple[int, int, int, list[tuple[Oid, Any]]]]:
    tag, body, end = read_tlv(data)
    if tag != 0x30 or end != len(data):
        raise SnmpError("not an SNMP message")
    parts = seq_items(body)
    if len(parts) != 3 or parts[0][0] != 0x02 or parts[1][0] != 0x04:
        raise SnmpError("not an SNMP message")
    ver = dec_int(parts[0][1])
    if ver != 1:
        raise SnmpError(f"unexpected SNMP version {ver}")
    ptag, pbody = parts[2]
    if ptag != RESPONSE:
        raise SnmpError(f"unexpected PDU type {ptag:#x}")
    return parts[1][1], ptag, parse_pdu(ptag, pbody)


def sec_params(engine_id: bytes, boots: int, etime: int, user: bytes, auth: bytes, priv: bytes) -> bytes:
    return enc_str(tlv(0x30, enc_str(engine_id) + enc_int(boots) + enc_int(etime) + enc_str(user) + enc_str(auth) + enc_str(priv)))


def parse_sec_params(blob: bytes) -> tuple[bytes, int, int, bytes, bytes, bytes]:
    tag, body, _ = read_tlv(blob)
    parts = seq_items(body) if tag == 0x30 else []
    if len(parts) != 6 or [t for t, _ in parts] != [4, 2, 2, 4, 4, 4]:
        raise SnmpError("malformed security parameters")
    return parts[0][1], dec_int(parts[1][1]), dec_int(parts[2][1]), parts[3][1], parts[4][1], parts[5][1]


def build_v3(msg_id: int, flags: int, params: bytes, scoped: bytes) -> bytes:
    header = tlv(0x30, enc_int(msg_id) + enc_int(MAX_MESSAGE) + enc_str(bytes([flags])) + enc_int(3))
    return tlv(0x30, enc_int(3) + header + params + scoped)


def scoped_pdu(context_engine: bytes, context: bytes, pdu: bytes) -> bytes:
    return tlv(0x30, enc_str(context_engine) + enc_str(context) + pdu)


# ---- the client ----------------------------------------------------------------------------------------------------


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, q: "asyncio.Queue[bytes]") -> None:
        self.q = q

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.q.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        self.q.put_nowait(b"")


class SnmpClient:
    """One agent. ``get`` and ``walk`` (GETBULK) only. v2c: ``community``. v3: ``user``, ``auth`` = (protocol, key
    text) and optionally ``priv`` = ("aes", key text); no ``priv`` means authNoPriv. ``ConnectionError`` when the
    agent does not answer, ``SnmpAuthError`` when it rejects the credentials, ``SnmpError`` for anything malformed."""

    def __init__(self, host: str, port: int = 161, *, version: str = "2c", community: str = "", user: str = "",
                 auth: tuple[str, str] | None = None, priv: tuple[str, str] | None = None, context: str = "",
                 timeout: float = 2.0, retries: int = 1, max_repetitions: int = 20,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if version not in ("2c", "3"):
            raise ValueError("version must be 2c or 3")
        if version == "3":
            if not user or auth is None or not auth[1]:
                raise ValueError("SNMPv3 needs a user and an authentication key")
            if auth[0] not in AUTH_PROTOCOLS:
                raise ValueError("unknown authentication protocol")
            if priv is not None and (priv[0] not in PRIV_PROTOCOLS or not priv[1]):
                raise ValueError("unknown privacy protocol or empty privacy key")
        elif not community:
            raise ValueError("SNMPv2c needs a community")
        self.host, self.port, self.version = host, port, version
        self.community, self.user, self.auth, self.priv = community.encode(), user.encode(), auth, priv
        self.context = context.encode()
        self.timeout, self.retries, self.max_repetitions = timeout, max(0, retries), max(1, min(max_repetitions, 100))
        self._mono = monotonic
        self._transport: asyncio.DatagramTransport | None = None
        self._q: asyncio.Queue[bytes] = asyncio.Queue()
        self._id = int.from_bytes(os.urandom(3), "big") + 1
        self._engine = b""
        self._boots = 0
        self._etime0 = 0
        self._mono0 = 0.0
        self._akey = self._pkey = b""
        self.requests = 0        # datagrams sent, for the caller's rate accounting

    # -- transport

    async def _open(self) -> None:
        if self._transport is not None:
            return
        try:
            family, addr = await asyncio.wait_for(resolve(self.host, self.port), self.timeout)
        except (OSError, UnicodeError, asyncio.TimeoutError, TimeoutError):
            raise ConnectionError("cannot resolve the name") from None
        try:
            self._transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Proto(self._q), remote_addr=(addr, self.port), family=family)
        except OSError as e:
            raise ConnectionError(f"cannot send ({e.strerror or type(e).__name__})") from None

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def _next_id(self) -> int:
        self._id = self._id % 0x7FFFFFF0 + 1
        return self._id

    async def _exchange(self, packet: bytes, accept: Callable[[bytes], Any]) -> Any:
        """Send ``packet``; ``accept(datagram)`` returns a result, or None for a datagram that is not the answer
        (another request id: ignored). Resends ``retries`` times; ``ConnectionError`` on silence."""
        await self._open()
        assert self._transport is not None
        for _ in range(self.retries + 1):
            while not self._q.empty():
                self._q.get_nowait()
            self._transport.sendto(packet)
            self.requests += 1
            deadline = self._mono() + self.timeout
            while True:
                left = deadline - self._mono()
                if left <= 0:
                    break
                try:
                    data = await asyncio.wait_for(self._q.get(), left)
                except (asyncio.TimeoutError, TimeoutError):
                    break
                if not data:
                    raise ConnectionError("the host refused the packet")
                r = accept(data)
                if r is not None:
                    return r
        raise ConnectionError("no reply" + (" (wrong community, SNMP off, or a firewall)" if self.version == "2c" else ""))

    # -- v2c

    async def _request_v2c(self, kind: int, oids: Sequence[Oid], nonrep: int = 0, maxrep: int = 0) -> list[tuple[Oid, Any]]:
        rid = self._next_id()
        packet = build_v2c(self.community, build_pdu(kind, rid, oids, non_repeaters=nonrep, max_repetitions=maxrep))

        def accept(data: bytes) -> Any:
            community, _, (r, err, idx, vbs) = parse_v2c(data)
            if r != rid:
                return None
            if community != self.community:
                return None
            return err, idx, vbs

        err, idx, vbs = await self._exchange(packet, accept)
        return self._check(err, idx, vbs)

    @staticmethod
    def _check(err: int, idx: int, vbs: list[tuple[Oid, Any]]) -> list[tuple[Oid, Any]]:
        if err == 0:
            return vbs
        names = {1: "tooBig", 2: "noSuchName", 3: "badValue", 4: "readOnly", 5: "genErr", 6: "noAccess"}
        raise SnmpError(f"the agent answered error {names.get(err, err)}")

    # -- v3

    def _hdr_flags(self, reportable: bool = True) -> int:
        return (1 if self.auth else 0) | (2 if self.priv else 0) | (4 if reportable else 0)

    def _engine_time(self) -> tuple[int, int]:
        return self._boots, self._etime0 + int(self._mono() - self._mono0)

    def _set_engine(self, engine: bytes, boots: int, etime: int) -> None:
        if engine != self._engine:
            self._engine = engine
            assert self.auth is not None
            self._akey = localize_key(self.auth[0], self.auth[1].encode(), engine)
            if self.priv:
                self._pkey = localize_key(self.auth[0], self.priv[1].encode(), engine)
        self._boots, self._etime0, self._mono0 = boots, etime, self._mono()

    def _decode_v3(self, data: bytes, mid: int) -> tuple[int, int, int, list[tuple[Oid, Any]], tuple[bytes, int, int]] | None:
        """(pdu tag, ...) of a reply to message ``mid``, or None when it is another message's."""
        tag, body, end = read_tlv(data)
        parts = seq_items(body) if tag == 0x30 and end == len(data) else []
        if len(parts) != 4 or parts[0][0] != 0x02 or dec_int(parts[0][1]) != 3:
            raise SnmpError("not an SNMPv3 message")
        hdr = seq_items(parts[1][1]) if parts[1][0] == 0x30 else []
        if len(hdr) != 4:
            raise SnmpError("malformed header")
        if dec_int(hdr[0][1]) != mid:
            return None
        flags = hdr[2][1][0] if hdr[2][1] else 0
        if dec_int(hdr[3][1]) != 3 or parts[2][0] != 0x04:
            raise SnmpError("unsupported security model")
        engine, boots, etime, user, authp, privp = parse_sec_params(parts[2][1])
        verified = False
        if flags & 1 and self.auth is not None and engine == self._engine and self._akey:
            n = AUTH_PROTOCOLS[self.auth[0]][1]
            if len(authp) != n:
                raise SnmpAuthError("bad authentication parameters")
            blank = data.replace(authp, b"\0" * n, 1)
            if not hmac.compare_digest(auth_digest(self.auth[0], self._akey, blank), authp):
                raise SnmpAuthError("the answer's digest is wrong (wrong authentication key?)")
            verified = True
        scoped = parts[3]
        if flags & 2:
            if scoped[0] != 0x04 or not self.priv or not self._pkey:
                raise SnmpAuthError("encrypted answer, but no privacy key")
            plain = aes_crypt(self._pkey, boots, etime, privp, scoped[1], False)
            stag, sbody, _ = read_tlv(plain)
            if stag != 0x30:
                raise SnmpAuthError("could not decrypt the answer (wrong privacy key?)")
        else:
            stag, sbody = scoped
        sp = seq_items(sbody) if stag == 0x30 else []
        if len(sp) != 3 or sp[2][0] not in (RESPONSE, REPORT):
            raise SnmpError("malformed scoped PDU")
        if sp[2][0] == RESPONSE and self.auth is not None and not verified:   # only a report may come unauthenticated
            raise SnmpAuthError("the agent answered without authentication")
        rid, err, idx, vbs = parse_pdu(*sp[2])
        return sp[2][0], err, idx, vbs, (engine, boots, etime)

    async def _v3_send(self, pdu: bytes, authoritative: bool = True) -> Any:
        mid = self._next_id()
        if authoritative:
            boots, etime = self._engine_time()
            flags = self._hdr_flags()
            sp = scoped_pdu(self._engine, self.context, pdu)
            privp = b""
            if self.priv:
                privp = os.urandom(8)
                sp = enc_str(aes_crypt(self._pkey, boots, etime, privp, sp, True))
            assert self.auth is not None
            n = AUTH_PROTOCOLS[self.auth[0]][1]
            msg = build_v3(mid, flags, sec_params(self._engine, boots, etime, self.user, b"\0" * n, privp), sp)
            # the authentication parameters sit right before the privacy parameters, which end where the scoped PDU
            # starts: fill them in by position (a search for the zero placeholder could hit the engine id first)
            at = len(msg) - len(sp) - len(enc_str(privp)) - n
            if msg[at - 2:at] != bytes([0x04, n]):
                raise AssertionError("authentication parameters not where expected")
            msg = msg[:at] + auth_digest(self.auth[0], self._akey, msg) + msg[at + n:]
        else:   # discovery: no user, no security
            msg = build_v3(mid, 4, sec_params(b"", 0, 0, b"", b"", b""), scoped_pdu(b"", b"", pdu))

        def accept(data: bytes) -> Any:
            return self._decode_v3(data, mid)

        return await self._exchange(msg, accept)

    async def _discover(self) -> None:
        rid = self._next_id()
        pdu = build_pdu(GET, rid, [], )
        r = await self._v3_send(pdu, authoritative=False)
        _tag, _err, _idx, _vbs, (engine, boots, etime) = r
        if not engine:
            raise SnmpError("the agent did not tell its engine id")
        self._engine = b""
        self._set_engine(engine, boots, etime)

    async def _request_v3(self, kind: int, oids: Sequence[Oid], nonrep: int = 0, maxrep: int = 0) -> list[tuple[Oid, Any]]:
        for attempt in range(4):
            if not self._engine:
                await self._discover()
            pdu = build_pdu(kind, self._next_id(), oids, non_repeaters=nonrep, max_repetitions=maxrep)
            tag, err, idx, vbs, (engine, boots, etime) = await self._v3_send(pdu)
            if tag == REPORT:
                oid = vbs[0][0] if vbs else ()
                if oid == STATS_NOT_IN_TIME:
                    self._set_engine(engine, boots, etime)
                    continue
                if oid == STATS_UNKNOWN_ENGINE:
                    self._engine = b""
                    continue
                if oid == STATS_UNKNOWN_USER:
                    raise SnmpAuthError("the agent does not know this SNMPv3 user")
                if oid == STATS_WRONG_DIGEST:
                    raise SnmpAuthError("the agent rejected the authentication key or protocol")
                if oid == STATS_UNSUPPORTED_LEVEL:
                    raise SnmpAuthError("the agent does not accept this security level for the user")
                if oid == STATS_DECRYPT:
                    raise SnmpAuthError("the agent could not decrypt the request (wrong privacy key or protocol)")
                raise SnmpError("the agent answered with a report")
            if engine == self._engine and (boots != self._boots or abs(etime - self._engine_time()[1]) > 120):
                self._set_engine(engine, boots, etime)   # the agent rebooted or its clock moved: follow it
            return self._check(err, idx, vbs)
        raise ConnectionError("could not synchronise with the agent's clock")

    async def _request(self, kind: int, oids: Sequence[Oid], nonrep: int = 0, maxrep: int = 0) -> list[tuple[Oid, Any]]:
        if self.version == "3":
            return await self._request_v3(kind, oids, nonrep, maxrep)
        return await self._request_v2c(kind, oids, nonrep, maxrep)

    # -- the two read operations

    async def get(self, oids: Sequence[Oid], batch: int = 10) -> dict[Oid, Any]:
        """Value of each OID (``noSuchObject``/``noSuchInstance`` values are left out)."""
        out: dict[Oid, Any] = {}
        for i in range(0, len(oids), batch):
            chunk = oids[i:i + batch]
            for oid, v in await self._request(GET, chunk):
                if not is_missing(v):
                    out[oid] = v
        return out

    async def walk(self, root: Oid, limit: int = 4000) -> list[tuple[Oid, Any]]:
        """Everything under ``root`` with GETBULK. At most ``limit`` rows; stops when the agent stops making progress."""
        out: list[tuple[Oid, Any]] = []
        last = root
        while len(out) < limit:
            rows = await self._request(GETBULK, [last], 0, self.max_repetitions)
            if not rows:
                break
            done = False
            for oid, v in rows:
                if is_missing(v) or oid[:len(root)] != root or oid <= last:
                    done = True
                    break
                out.append((oid, v))
                last = oid
                if len(out) >= limit:
                    break
            if done:
                break
        return out

    def reset(self) -> None:
        """Forget the engine (a new discovery on the next request) and close the socket."""
        self._engine = b""
        self.close()
