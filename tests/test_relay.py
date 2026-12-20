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
