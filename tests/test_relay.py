import asyncio
import socket
import subprocess
import sys
import time

import pytest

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
    src.sendto(b"z" * 65000, bound)
    got = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 70000)
    assert got[0] == payload
    got = await asyncio.get_running_loop().run_in_executor(None, dst.recvfrom, 70000)
    assert got[0] == b"z" * 65000
    stop.set()
    r = await asyncio.wait_for(task, 3)
    assert r.forwarded == 2 and r.dropped == 1
    src.close()
    dst.close()


def test_size_cap():
    r = relay.Relay(("127.0.0.1", 9), max_size=10)

    class Tx:
        sent = []

        def sendto(self, d, a):
            self.sent.append(d)

    r.attach(None, Tx())
    r.datagram_received(b"a" * 10, ("x", 1))
    r.datagram_received(b"a" * 9, ("x", 1))
    assert r.dropped == 1 and r.forwarded == 1


def test_cli_sigterm_and_bad_args():
    assert relay.main(["udp", "--to", "nonsense"]) == 2
    dst = _sock()
    probe = _sock()
    port = probe.getsockname()[1]
    probe.close()
    p = subprocess.Popen([sys.executable, "-m", "ttywall", "relay", "udp", "--listen", f"127.0.0.1:{port}",
                          "--to", "%s:%d" % dst.getsockname()], stderr=subprocess.PIPE,
                         env={"TTYWALL_NO_DROP": "1", "PYTHONPATH": "src", "PATH": "/usr/bin:/bin"})
    time.sleep(1.5)
    p.terminate()
    assert p.wait(5) == 0
    assert b"stopped" in p.stderr.read()
    dst.close()
