"""mDNS advertisement (server) and discovery (client), over loopback unicast (no multicast needed)."""

from __future__ import annotations

import asyncio
import importlib.machinery
import importlib.util
import threading
from pathlib import Path

from ttywall import mdns
from ttywall.config import build_config

CLIENT = Path(__file__).resolve().parents[1] / "client" / "ttywall-tty"


def load_client():
    loader = importlib.machinery.SourceFileLoader("ttywall_tty_mdns", str(CLIENT))
    spec = importlib.util.spec_from_loader("ttywall_tty_mdns", loader)
    m = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["ttywall_tty_mdns"] = m
    loader.exec_module(m)
    return m


def test_response_roundtrip_both_parsers():
    pkt = mdns.build_response("node1", 8443, ["192.0.2.10", "192.0.2.11"])
    assert mdns.parse_response(pkt) == [{"host": "node1", "port": 8443, "addrs": ["192.0.2.10", "192.0.2.11"]}]
    assert load_client().mdns_parse(pkt) == [("node1", 8443, ["192.0.2.10", "192.0.2.11"])]
    gone = mdns.build_response("node1", 8443, ["192.0.2.10"], ttl=0)
    assert mdns.parse_response(gone) == [] and load_client().mdns_parse(gone) == []


def test_garbage_is_ignored():
    tt = load_client()
    for d in (b"", b"\x00" * 5, b"\x00\x00\x84\x00" + b"\xff" * 40, b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\xc0\x0c"):
        assert mdns.parse_questions(d) == [] and mdns.parse_response(d) == [] and tt.mdns_parse(d) == []


def test_client_finds_responder_by_unicast():
    tt = load_client()
    ready = threading.Event()
    box: dict = {}

    def serve():
        async def go():
            loop = asyncio.get_running_loop()
            t, proto = await loop.create_datagram_endpoint(
                lambda: mdns.Responder("node1", 8443, lambda: ["192.0.2.10"], group=None),
                local_addr=("127.0.0.1", 0))
            box["port"] = t.get_extra_info("sockname")[1]
            box["stop"] = asyncio.Event()
            box["loop"] = loop
            ready.set()
            await box["stop"].wait()
            t.close()
        asyncio.run(go())

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    assert ready.wait(5)
    try:
        assert tt.mdns_discover(1.0, ("127.0.0.1", box["port"])) == ["https://192.0.2.10:8443"]
        assert tt.mdns_discover(0.3, ("127.0.0.1", 9)) == []
    finally:
        box["loop"].call_soon_threadsafe(box["stop"].set)
        th.join(3)


def test_config_default_off_and_enabled():
    assert build_config({}).mdns is None
    assert build_config({"server": {"mdns": {"enabled": False}}}).mdns is None
    assert build_config({"server": {"mdns": {"enabled": True, "name": "wall"}}}).mdns == {"enabled": True, "name": "wall"}


def test_label():
    assert mdns.label("Wall Room_1") == "wall-room-1"


def _query(name: str, qtype: int, qid: int = 7) -> bytes:
    import struct
    return struct.pack(">HHHHHH", qid, 0, 1, 0, 0, 0) + mdns._name(name) + struct.pack(">HH", qtype, 1)


class _Sink:
    def __init__(self):
        self.sent: list = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))


def test_responder_answers_and_limits():
    r = mdns.Responder("node1", 8443, lambda: ["192.0.2.10"])
    r.transport = _Sink()
    # legacy unicast: reply to the asker with its id, its question repeated, a short TTL
    r.datagram_received(_query(mdns.SERVICE, mdns.T_PTR, 0x1234), ("192.0.2.50", 40000))
    data, addr = r.transport.sent[-1]
    assert addr == ("192.0.2.50", 40000) and data[:2] == b"\x12\x34" and data[4:6] == b"\x00\x01"
    assert mdns.parse_response(data) == [{"host": "node1", "port": 8443, "addrs": ["192.0.2.10"]}]
    assert b"\x00\x00\x00\x0a" in data  # TTL 10
    # the host's A record is answered too; unrelated names are not
    r.datagram_received(_query("node1.local", mdns.T_A), ("192.0.2.50", 40001))
    assert len(r.transport.sent) == 2
    r.datagram_received(_query("_other._tcp.local", mdns.T_PTR), ("192.0.2.50", 40001))
    assert len(r.transport.sent) == 2
    # multicast answers at most once a second
    for _ in range(5):
        r.datagram_received(_query(mdns.SERVICE, mdns.T_PTR), ("192.0.2.51", mdns.PORT))
    assert [a for _d, a in r.transport.sent].count((mdns.GROUP, mdns.PORT)) == 1
