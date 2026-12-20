import asyncio
import socket
import os
import subprocess
import sys

import pytest

import ttywall
from ttywall import relay


def test_parse_addr():
    assert relay.parse_addr("0.0.0.0:50222") == ("0.0.0.0", 50222)
    assert relay.parse_addr("50223", "127.0.0.1") == ("127.0.0.1", 50223)
    assert relay.parse_addr(":1") == ("0.0.0.0", 1)
    assert relay.parse_addr("[::1]:9") == ("::1", 9)
    for bad in ("x:y", "h:0", "h:70000"):
        with pytest.raises(ValueError):
            relay.parse_addr(bad)


def _sock():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(3)
    return s


async def test_forwards_unchanged_and_stops():
    dst = _sock()
    stop = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(relay.serve(("127.0.0.1", 0), dst.getsockname(), stop, ready))
    bound = await asyncio.wait_for(ready, 3)
    src = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = b'{"type":"obs_st","x":1}\x00\xff'
    src.sendto(payload, bound)
    src.sendto(b"", bound)  # empty: dropped
    src.sendto(b"z" * 9000, bound)  # above the default cap: dropped
    src.sendto(b"y" * 8192, bound)
    got = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 70000)
    assert got[0] == payload
    got = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 70000)
    assert got[0] == b"y" * 8192
    stop.set()
    r = await asyncio.wait_for(task, 3)
    assert r.forwarded == 2 and r.dropped == 2
    src.close()
    dst.close()


class _Tx:
    def __init__(self, queued=0):
        self.sent = []
        self.queued = queued

    def sendto(self, d, a):
        self.sent.append((d, a))

    def get_write_buffer_size(self):
        return self.queued


def test_size_cap():
    r = relay.Relay(("127.0.0.1", 9), max_size=10)
    tx = _Tx()
    r.attach(None, tx, 40000)
    r.datagram_received(b"a" * 11, ("x", 1))
    r.datagram_received(b"a" * 10, ("x", 1))
    assert r.dropped == 1 and r.forwarded == 1
    assert tx.sent == [(b"a" * 10, ("127.0.0.1", 9))]
    assert relay.Relay(("h", 1)).max_size == 8192  # default: far above a Tempest packet, far below 64 KiB


def test_own_packets_and_full_queue_are_dropped():
    r = relay.Relay(("127.0.0.1", 9))
    r.attach(None, _Tx(), 40000)
    r.datagram_received(b"x", ("127.0.0.1", 40000))  # came back from our own sending socket: a loop
    assert r.dropped == 1 and r.forwarded == 0
    r.attach(None, _Tx(queued=relay.MAX_QUEUED + 1), 40000)
    r.datagram_received(b"x", ("192.0.2.5", 50222))
    assert r.dropped == 2 and r.forwarded == 0


async def test_target_pointing_at_itself_does_not_loop():
    probe = _sock()
    port = probe.getsockname()[1]
    probe.close()
    stop = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(relay.serve(("127.0.0.1", port), ("127.0.0.1", port), stop, ready))
    await asyncio.wait_for(ready, 3)
    src = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    src.sendto(b"once", ("127.0.0.1", port))
    await asyncio.sleep(0.3)
    stop.set()
    r = await asyncio.wait_for(task, 3)
    assert r.forwarded == 1 and r.dropped == 1
    src.close()


async def test_target_by_name_is_resolved_once():
    dst = _sock()
    stop = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(relay.serve(("127.0.0.1", 0), ("localhost", dst.getsockname()[1]), stop, ready))
    bound = await asyncio.wait_for(ready, 3)
    src = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    src.sendto(b"hub", bound)
    got = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 100)
    assert got[0] == b"hub"
    stop.set()
    r = await asyncio.wait_for(task, 3)
    assert r.target[0] in ("127.0.0.1", "::1") and r.forwarded == 1
    src.close()
    dst.close()


def test_cli_sigterm_and_bad_args():
    assert relay.main(["udp", "--to", "nonsense"]) == 2
    assert relay.main(["udp", "--to", "127.0.0.1:9", "--max-size", "70000"]) == 2
    dst = _sock()
    probe = _sock()
    port = probe.getsockname()[1]
    probe.close()
    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(ttywall.__file__)))
    p = subprocess.Popen([sys.executable, "-m", "ttywall", "relay", "udp", "--listen", f"127.0.0.1:{port}",
                          "--to", "%s:%d" % dst.getsockname()], stderr=subprocess.PIPE,
                         env={"TTYWALL_NO_DROP": "1", "PYTHONPATH": src_dir, "PATH": "/usr/bin:/bin"})
    try:
        line = p.stderr.readline()  # the "relaying" line comes after the signal handlers are in place
        assert b"relaying UDP" in line, line
        p.terminate()
        assert p.wait(10) == 0
        assert b"stopped" in p.stderr.read()
    finally:
        if p.poll() is None:
            p.kill()
        dst.close()


def test_parse_forward():
    r = relay.parse_forward("mdns>127.0.0.1:5354,iface=eth0,sender=1")
    assert r.groups == ("224.0.0.251", "ff02::fb") and r.listen[1] == 5353
    assert r.target == ("127.0.0.1", 5354) and r.iface == "eth0" and r.sender
    r = relay.parse_forward("ssdp>h.example.net:1901", "lan0")
    assert r.groups == ("239.255.255.250",) and r.iface == "lan0" and not r.sender
    r = relay.parse_forward("mcast:239.1.2.3:4000>127.0.0.1:4001,max-size=100")
    assert r.groups == ("239.1.2.3",) and r.listen[1] == 4000 and r.max_size == 100
    r = relay.parse_forward("udp:50222>127.0.0.1:50223")
    assert r.groups == () and r.listen == ("0.0.0.0", 50222)
    for bad in ("nothing", "foo>127.0.0.1:1", "mcast:10.0.0.1:5>127.0.0.1:1", "mdns>224.0.0.251:5353",
                "mdns>255.255.255.255:9", "mdns>127.0.0.1:1,x=1", "mdns>127.0.0.1:1,max-size=0", "mdns>:"):
        with pytest.raises(ValueError):
            relay.parse_forward(bad)


def test_sender_frame_roundtrip():
    for addr in (("192.0.2.7", 5353), ("2001:db8::1", 9)):
        assert relay.unwrap_sender(relay.wrap_sender(addr, b"\x00pay")) == (addr, b"\x00pay")
    with pytest.raises(ValueError):
        relay.unwrap_sender(b"plain")
    r = relay.Relay(("127.0.0.1", 9), sender=True)
    tx = _Tx()
    r.attach(None, tx, 1)
    r.datagram_received(b"hi", ("192.0.2.7", 40))
    assert relay.unwrap_sender(tx.sent[0][0]) == (("192.0.2.7", 40), b"hi")
    plain = relay.Relay(("127.0.0.1", 9))  # default: unchanged bytes (weatherflow)
    plain.attach(None, tx, 1)
    plain.datagram_received(b"hi", ("192.0.2.7", 40))
    assert tx.sent[1][0] == b"hi"


async def test_several_rules_one_process():
    d1, d2 = _sock(), _sock()
    stop = asyncio.Event()
    rules = [relay.Rule(target=d1.getsockname(), listen=("127.0.0.1", 0)),
             relay.Rule(target=d2.getsockname(), listen=("127.0.0.1", 0), sender=True)]
    ready = [asyncio.get_running_loop().create_future() for _ in rules]
    tasks = [asyncio.create_task(relay.serve(r.listen, r.target, stop, f, sender=r.sender))
             for r, f in zip(rules, ready)]
    b1, b2 = [await asyncio.wait_for(f, 3) for f in ready]
    src = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    src.sendto(b"one", b1)
    src.sendto(b"two", b2)
    loop = asyncio.get_running_loop()
    assert (await loop.run_in_executor(None, d1.recvfrom, 100))[0] == b"one"
    assert relay.unwrap_sender((await loop.run_in_executor(None, d2.recvfrom, 100))[0])[1] == b"two"
    stop.set()
    await asyncio.gather(*tasks)


async def test_serve_rules_fails_all_when_one_cannot_start():
    busy = _sock()
    rules = [relay.Rule(target=("127.0.0.1", 9), listen=("127.0.0.1", 0)),
             relay.Rule(target=("127.0.0.1", 9), listen=busy.getsockname())]
    with pytest.raises(OSError):
        await asyncio.wait_for(relay.serve_rules(rules), 5)
    busy.close()


async def test_multicast_join_and_receive_only():
    try:
        probe = relay.multicast_socket("239.255.77.1", 0, "lo")
    except OSError:
        pytest.skip("no multicast on this host")
    port = probe.getsockname()[1]
    probe.close()
    dst = _sock()
    stop = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(relay.serve(("0.0.0.0", port), dst.getsockname(), stop, ready,
                                           groups=("239.255.77.1",), iface="lo", sender=True))
    try:
        await asyncio.wait_for(ready, 3)
    except OSError:
        pytest.skip("no multicast on this host")
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("127.0.0.1"))
    tx.sendto(b"hello", ("239.255.77.1", port))
    try:
        data = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 100)
    except socket.timeout:
        pytest.skip("multicast loopback not delivered in this sandbox")
    finally:
        stop.set()
        await task
    assert relay.unwrap_sender(data[0])[1] == b"hello"


def test_cli_forward_env_and_errors(monkeypatch):
    monkeypatch.delenv("TTYWALL_RELAY_FORWARDS", raising=False)
    assert relay.main(["forward"]) == 2  # nothing to forward
    assert relay.main(["forward", "-f", "bogus"]) == 2
    monkeypatch.setenv("TTYWALL_RELAY_FORWARDS", "mdns>127.0.0.1:1;;nonsense")
    assert relay.main(["forward"]) == 2


def test_ifindex_by_name_address_and_unknown():
    lo = socket.if_nametoindex("lo")
    assert relay._ifindex("lo") == lo
    assert relay._ifindex("127.0.0.1") == lo  # an address names its interface (IPv6 groups need the index)
    with pytest.raises(OSError):
        relay._ifindex("no-such-if0")
    with pytest.raises(OSError):
        relay._ifindex("192.0.2.254")
    with pytest.raises(ValueError):
        relay.parse_forward("mdns>127.0.0.1:1,sender=maybe")


async def test_two_rules_pointing_at_each_other_do_not_loop():
    a, b = _sock(), _sock()  # reserve two free ports, then free them for the relay
    pa, pb = a.getsockname()[1], b.getsockname()[1]
    a.close()
    b.close()
    stop = asyncio.Event()
    rules = [relay.Rule(target=("127.0.0.1", pb), listen=("127.0.0.1", pa)),
             relay.Rule(target=("127.0.0.1", pa), listen=("127.0.0.1", pb))]
    task = asyncio.create_task(relay.serve_rules(rules, stop))
    await asyncio.sleep(0.3)
    src = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    src.sendto(b"x", ("127.0.0.1", pa))
    await asyncio.sleep(0.3)
    stop.set()
    first, second = await asyncio.wait_for(task, 5)
    src.close()
    assert first.forwarded == 1 and second.forwarded == 0 and second.dropped == 1


def test_multicast_sockets_bind_the_group_not_every_address():
    try:
        s4 = relay.multicast_socket("239.255.77.2", 0, "lo")
    except OSError:
        pytest.skip("no multicast on this host")
    try:
        assert s4.getsockname()[0] == "239.255.77.2"
    finally:
        s4.close()
    try:
        s6 = relay.multicast_socket("ff02::fb", 0, "lo")
    except OSError:
        pytest.skip("no IPv6 multicast on this host")
    try:
        name = s6.getsockname()
        assert name[0] == "ff02::fb" and name[3] == socket.if_nametoindex("lo")
    finally:
        s6.close()


def test_default_ipv6_interface_from_the_route_table(tmp_path):
    lo = socket.if_nametoindex("lo")
    z = "0" * 32
    table = tmp_path / "ipv6_route"
    table.write_text(f"fe80{'0' * 28} 40 {z} 00 {z} 00000100 00000001 00000000 00000001 lo\n"
                     f"{z} 00 {z} 00 {z} 00000400 00000001 00000000 00200200 lo\n"
                     f"{z} 00 {z} 00 {'2' * 32} 00000400 00000001 00000000 00000003 lo\n")
    with pytest.raises(OSError):  # only loopback default routes: no interface to use
        relay._default_ifindex_v6(str(table))
    table.write_text(f"{z} 00 {z} 00 {'2' * 32} 00000400 00000001 00000000 00000003 lo\n"
                     f"{z} 00 {z} 00 {'2' * 32} 00000400 00000001 00000000 00000003 {socket.if_indextoname(lo)}x\n")
    with pytest.raises(OSError):  # an interface that does not exist is skipped
        relay._default_ifindex_v6(str(table))
    with pytest.raises(OSError):
        relay._default_ifindex_v6(str(tmp_path / "missing"))


def test_default_ipv6_interface_is_the_default_route_one(tmp_path, monkeypatch):
    z = "0" * 32
    table = tmp_path / "ipv6_route"
    table.write_text(f"fe80{'0' * 28} 40 {z} 00 {z} 00000100 00000001 00000000 00000001 eth9\n"
                     f"{z} 00 {z} 00 {'2' * 32} 00000400 00000001 00000000 00000003 eth7\n")
    monkeypatch.setattr(relay.socket, "if_nametoindex", lambda name: {"eth7": 7, "eth9": 9}[name])
    assert relay._default_ifindex_v6(str(table)) == 7


@pytest.mark.parametrize("bad", ["0.0.0.0", "::", "192.0.2.7"])
def test_multicast_socket_refuses_a_non_multicast_address(bad):
    with pytest.raises(ValueError):
        relay.multicast_socket(bad, 0)
