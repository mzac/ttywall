"""Bell on critical (#135): the client rings BEL on its console when the server asks (wire.md 2.5)."""
from __future__ import annotations

import asyncio
import json

from tests.client.test_keys import FakeTty, mk_client


async def test_hello_lists_the_bell(tt, tmp_path):
    c, _ = mk_client(tt, tmp_path)
    assert "bell" in json.loads(c.hello()[1:])["caps"]


async def test_bell_rings_count_times_within_limits(tt, tmp_path):
    tty = FakeTty()
    c, _ = mk_client(tt, tmp_path, tty=tty)
    await c.handle_control(b'{"bell": {"count": 2}}')
    await asyncio.sleep(0.5)
    assert tty.out == b"\a\a"
    tty.out = b""
    await c.handle_control(b'{"bell": {"count": 2}}')  # inside the 2 s gap: ignored
    await asyncio.sleep(0.1)
    assert tty.out == b""


async def test_bell_count_is_clamped_and_junk_is_one(tt, tmp_path):
    for count, n in ((99, 5), (0, 1), ("x", 1), (True, 1), (None, 1)):
        tty = FakeTty()
        c, _ = mk_client(tt, tmp_path, tty=tty)
        await c.handle_control(json.dumps({"bell": {"count": count}}).encode())
        await asyncio.sleep(0.3 * n + 0.2)
        assert tty.out == b"\a" * n, count


async def test_bell_true_is_not_a_ring(tt, tmp_path):
    tty = FakeTty()
    c, _ = mk_client(tt, tmp_path, tty=tty)
    await c.handle_control(b'{"bell": true}')
    await asyncio.sleep(0.1)
    assert tty.out == b""
