"""The SNMP client (plugins/_snmp.py) against a fake UDP agent: BER, v2c, v3 authPriv, errors, read-only."""

from __future__ import annotations

import asyncio

import pytest

from tests.plugins.fakes.snmp import FakeSnmp
from ttywall.plugins import _snmp as S

SYS = (1, 3, 6, 1, 2, 1, 1)
MIB = {SYS + (1, 0): b"Example switch", SYS + (3, 0): S.TimeTicks(123456), SYS + (5, 0): b"sw1",
       (1, 3, 6, 1, 2, 1, 2, 2, 1, 1, 1): 1, (1, 3, 6, 1, 2, 1, 2, 2, 1, 1, 2): 2,
       (1, 3, 6, 1, 2, 1, 2, 2, 1, 1, 3): 3, (1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 6, 1): S.Counter64(2 ** 40)}
IFINDEX = (1, 3, 6, 1, 2, 1, 2, 2, 1, 1)


@pytest.fixture
async def agents():
    made = []

    async def make(**kw):
        a = FakeSnmp(MIB, **kw)
        await a.start()
        made.append(a)
        return a

    yield make
    for a in made:
        a.stop()


def test_ber_known_bytes():
    pdu = S.build_pdu(S.GET, 1, [S.parse_oid("1.3.6.1.2.1.1.1.0")])
    msg = S.build_v2c(b"public", pdu)
    assert msg == bytes.fromhex("3026020101040670" "75626c6963a019020101020100020100300e300c06082b060102010101000500")
    for v in (0, 1, 127, 128, 255, 256, -1, -128, -129, 2 ** 31, -2 ** 31):
        assert S.dec_int(S.read_tlv(S.enc_int(v))[1]) == v
    assert S.dec_oid(S.read_tlv(S.enc_oid((1, 3, 6, 1, 4, 1, 99999, 128)))[1]) == (1, 3, 6, 1, 4, 1, 99999, 128)
    for bad in ("1", "1.x", "3.1", "1.40"):
        with pytest.raises(ValueError):
            S.parse_oid(bad)
    for cut in (b"", b"\x30", b"\x30\x05\x02", b"\x30\x80"):
        with pytest.raises(S.SnmpError):
            S.read_tlv(cut)


def test_no_write_requests_can_be_built():
    assert not hasattr(S, "SET") and 0xA3 not in S.READ_PDUS
    for kind in (0xA3, 0xA6, 0xA7, 0xA4):
        with pytest.raises(ValueError):
            S.build_pdu(kind, 1, [(1, 3)])


def test_key_localisation_rfc3414_vectors():
    eid = bytes.fromhex("000000000000000000000002")
    assert S.localize_key("md5", b"maplesyrup", eid).hex() == "526f5eed9fcce26f8964c2930787d82b"
    assert S.localize_key("sha", b"maplesyrup", eid).hex() == "6695febc9288e36282235fc7151f128497b38f3f"


async def test_v2c_get_and_walk(agents):
    a = await agents()
    c = S.SnmpClient("127.0.0.1", a.port, community="public", timeout=0.5, max_repetitions=2)
    got = await c.get([SYS + (1, 0), SYS + (3, 0), SYS + (9, 0)])
    assert got[SYS + (1, 0)] == b"Example switch" and isinstance(got[SYS + (3, 0)], S.TimeTicks)
    assert SYS + (9, 0) not in got                       # noSuchObject is left out
    rows = await c.walk(IFINDEX)
    assert [v for _, v in rows] == [1, 2, 3]             # stops at the end of the subtree, across bulk replies
    hc = await c.get([(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 6, 1)])
    assert next(iter(hc.values())) == 2 ** 40 and isinstance(next(iter(hc.values())), S.Counter64)
    c.close()
    assert set(a.kinds) <= {S.GET, S.GETBULK} and not a.writes


async def test_v2c_wrong_community_and_silence_and_garbage(agents):
    a = await agents()
    c = S.SnmpClient("127.0.0.1", a.port, community="nope", timeout=0.2, retries=1)
    with pytest.raises(ConnectionError, match="no reply"):
        await c.get([SYS + (1, 0)])
    assert a.sent == 0
    c.close()
    g = await agents(garbage=True)
    c = S.SnmpClient("127.0.0.1", g.port, community="public", timeout=0.3)
    with pytest.raises(S.SnmpError):
        await c.get([SYS + (1, 0)])
    c.close()


@pytest.mark.parametrize("proto", ["md5", "sha", "sha256", "sha512"])
async def test_v3_auth_priv(agents, proto):
    a = await agents(users={"monitor": (proto, "auth-pass-1", "priv-pass-1")})
    c = S.SnmpClient("127.0.0.1", a.port, version="3", user="monitor", auth=(proto, "auth-pass-1"),
                     priv=("aes", "priv-pass-1"), timeout=0.5)
    assert (await c.get([SYS + (5, 0)]))[SYS + (5, 0)] == b"sw1"
    assert [v for _, v in await c.walk(IFINDEX)] == [1, 2, 3]
    c.close()
    assert not a.writes


async def test_v3_auth_no_priv(agents):
    a = await agents(users={"u": ("sha", "auth-pass-1", None)})
    c = S.SnmpClient("127.0.0.1", a.port, version="3", user="u", auth=("sha", "auth-pass-1"), timeout=0.5)
    assert (await c.get([SYS + (5, 0)]))[SYS + (5, 0)] == b"sw1"
    c.close()


@pytest.mark.parametrize("user,auth,priv", [("ghost", "auth-pass-1", "priv-pass-1"), ("monitor", "auth-pass-X", "priv-pass-1"),
                                            ("monitor", "auth-pass-1", None)])
async def test_v3_rejections_are_auth_errors(agents, user, auth, priv):
    a = await agents(users={"monitor": ("sha", "auth-pass-1", "priv-pass-1")})
    c = S.SnmpClient("127.0.0.1", a.port, version="3", user=user, auth=("sha", auth),
                     priv=("aes", priv) if priv else None, timeout=0.5)
    with pytest.raises(S.SnmpAuthError):
        await c.get([SYS + (5, 0)])
    c.close()


async def test_v3_wrong_priv_key_is_auth_error(agents):
    a = await agents(users={"monitor": ("sha", "auth-pass-1", "priv-pass-1")})
    c = S.SnmpClient("127.0.0.1", a.port, version="3", user="monitor", auth=("sha", "auth-pass-1"),
                     priv=("aes", "priv-pass-X"), timeout=0.3)
    with pytest.raises((S.SnmpAuthError, ConnectionError)):
        await c.get([SYS + (5, 0)])
    c.close()


async def test_v3_time_resync_after_agent_reboot(agents):
    a = await agents(users={"m": ("sha", "auth-pass-1", "priv-pass-1")})
    c = S.SnmpClient("127.0.0.1", a.port, version="3", user="m", auth=("sha", "auth-pass-1"), priv=("aes", "priv-pass-1"), timeout=0.5)
    await c.get([SYS + (5, 0)])
    a.boots += 1                                         # the agent rebooted: the cached engine time is stale
    a.etime = 5
    assert (await c.get([SYS + (5, 0)]))[SYS + (5, 0)] == b"sw1"
    c.close()


def test_client_argument_checks():
    for kw in ({"version": "1"}, {"version": "2c"}, {"version": "3"}, {"version": "3", "user": "u", "auth": ("des", "x")},
               {"version": "3", "user": "u", "auth": ("sha", "k"), "priv": ("des", "k")}):
        with pytest.raises(ValueError):
            S.SnmpClient("h", **kw)


async def test_v3_digest_goes_in_its_field_and_unauthenticated_answers_are_refused():
    engine = b"\x80" + b"\0" * 16                   # an engine id full of zeros: the digest must not land in it
    cl = S.SnmpClient("192.0.2.1", version="3", user="monitor", auth=("sha", "auth-pass-1"))
    cl._set_engine(engine, 1, 100)
    sent = []

    async def fake_exchange(packet, accept):
        sent.append(packet)
        return S.GET, 0, 0, [], (engine, 1, 100)

    cl._exchange = fake_exchange
    await cl._v3_send(S.build_pdu(S.GET, 1, [SYS + (5, 0)]))
    msg = sent[0]
    assert engine in msg
    params = S.parse_sec_params(S.seq_items(S.read_tlv(msg)[1])[2][1])
    assert params[0] == engine and len(params[4]) == 12 and params[4] != b"\0" * 12
    blank = msg.replace(params[4], b"\0" * 12)
    assert S.auth_digest("sha", cl._akey, blank) == params[4]
    # an answer without authentication is refused (only reports may come unauthenticated)
    pdu = S.tlv(S.RESPONSE, S.enc_int(1) + S.enc_int(0) + S.enc_int(0) + S.tlv(0x30, b""))
    reply = S.build_v3(7, 0, S.sec_params(engine, 1, 100, b"monitor", b"", b""), S.scoped_pdu(engine, b"", pdu))
    with pytest.raises(S.SnmpAuthError):
        cl._decode_v3(reply, 7)
