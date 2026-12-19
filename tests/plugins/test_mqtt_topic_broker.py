"""mqtt_topic's client against a real broker. Runs only with TTYWALL_TEST_MQTT=host:port (a throwaway Mosquitto)."""
from __future__ import annotations

import asyncio
import os

import aiomqtt
import pytest

from ttywall.plugins._mqtt import Subscriber

ADDR = os.environ.get("TTYWALL_TEST_MQTT")
pytestmark = pytest.mark.skipif(not ADDR, reason="TTYWALL_TEST_MQTT not set")


def _hp() -> tuple[str, int]:
    host, _, port = (ADDR or "").partition(":")
    return host, int(port or 1883)


async def _drain(sub: Subscriber, want: int, timeout: float = 5.0) -> list[tuple[str, bytes, bool]]:
    out: list[tuple[str, bytes, bool]] = []
    while len(out) < want:
        m = await sub.next(timeout)
        if m is None:
            break
        out.append(m)
    return out


@pytest.mark.parametrize("qos", [0, 1])
async def test_retained_and_live_messages(qos):
    host, port = _hp()
    base = "ttwtest/" + os.urandom(4).hex()
    async with aiomqtt.Client(host, port) as dev:
        await dev.publish(f"{base}/r", b"retained", qos=1, retain=True)
        sub = Subscriber(host, port, client_id="ttwtest-" + os.urandom(3).hex(), qos=qos)
        try:
            await sub.connect()
            assert await sub.subscribe([f"{base}/#"]) == []
            assert await _drain(sub, 1) == [(f"{base}/r", b"retained", True)]
            await dev.publish(f"{base}/live", b"7", qos=1)
            assert await _drain(sub, 1) == [(f"{base}/live", b"7", False)]
            assert 3 not in sub.sent                  # never a PUBLISH
            if qos == 1:
                assert sub.sent.count(4) == 2         # PUBACK for each QoS 1 delivery
            else:
                assert 4 not in sub.sent
        finally:
            await sub.close()
            await dev.publish(f"{base}/r", b"", qos=1, retain=True)


async def test_sys_topics_need_an_explicit_filter():
    host, port = _hp()
    sub = Subscriber(host, port, client_id="ttwtest-" + os.urandom(3).hex(), qos=1)
    try:
        await sub.connect()
        assert await sub.subscribe(["#", "$SYS/broker/version"]) == []
        # "#" does not match $SYS/..., the explicit filter does (Mosquitto keeps the version retained)
        loop = asyncio.get_running_loop()
        end, sys_topics = loop.time() + 15, set()
        while loop.time() < end and "$SYS/broker/version" not in sys_topics:
            m = await sub.next(1.0)
            if m is not None and m[0].startswith("$"):
                sys_topics.add(m[0])
        assert sys_topics == {"$SYS/broker/version"}
    finally:
        await sub.close()
