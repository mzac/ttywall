"""Runs only with TTYWALL_TEST_MQTT=host:port (a throwaway broker, e.g. mosquitto)."""
from __future__ import annotations

import asyncio
import json
import os

import aiomqtt
import pytest

from ttywall.control.mqtt import MqttBridge
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store

from .helpers import FakeRegistry, make_config

ADDR = os.environ.get("TTYWALL_TEST_MQTT")
pytestmark = pytest.mark.skipif(not ADDR, reason="TTYWALL_TEST_MQTT not set")


async def _collect(client, seen, until, timeout=10.0):
    async def go():
        async for m in client.messages:
            seen[str(m.topic)] = (m.payload.decode() if m.payload else "", m.retain)
            if until(seen):
                return
    await asyncio.wait_for(go(), timeout)


async def test_roundtrip(clock):
    host, _, port = ADDR.partition(":")
    cfg = make_config(host=host, port=int(port or 1883), instance="ttwtest" + os.urandom(2).hex())
    inst = cfg.mqtt["instance"]
    store = Store(clock=clock)
    store.publish("k8s", Snapshot(items=[Item("a", "pod x", Severity.CRIT)]))
    reg = FakeRegistry()
    bridge = MqttBridge(cfg, store, reg)
    task = asyncio.create_task(bridge.run())
    try:
        async with aiomqtt.Client(host, int(port or 1883)) as obs:
            await obs.subscribe([(f"{inst}/#", 1), ("homeassistant/#", 1)])
            seen: dict = {}
            await _collect(obs, seen, lambda s: f"{inst}/state" in s and f"{inst}/availability" in s
                           and any(t.endswith("_problems/config") for t in s))
            assert seen[f"{inst}/availability"][0] == "online"
            assert json.loads(seen[f"{inst}/state"][0])["critical"] == 1
            # command: ack all -> state shows 0 unacked
            await obs.publish(f"{inst}/ack_all/set", "PRESS", qos=1)
            seen.clear()
            await _collect(obs, seen, lambda s: f"{inst}/state" in s
                           and json.loads(s[f"{inst}/state"][0])["problems"] == 0)
            # home assistant restart: discovery is re-published
            seen.clear()
            await obs.publish("homeassistant/status", "online", qos=1)
            await _collect(obs, seen, lambda s: any(t.endswith("_problems/config") for t in s))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # a clean shutdown does not fire the LWT: the bridge must publish retained 'offline' itself
    async with aiomqtt.Client(host, int(port or 1883)) as obs:
        await obs.subscribe([(f"{inst}/availability", 1), (f"{inst}/display/+/availability", 1)])
        seen = {}
        await _collect(obs, seen, lambda s: len(s) >= 3, timeout=5)
        assert seen[f"{inst}/availability"] == ("offline", True)
        assert seen[f"{inst}/display/desk-1/availability"] == ("offline", True)
        assert seen[f"{inst}/display/wall.2/availability"] == ("offline", True)
    # clear retained topics we created
    async with aiomqtt.Client(host, int(port or 1883)) as c:
        from ttywall.control.mqtt import discovery_messages
        for t, _, _ in discovery_messages(cfg):
            await c.publish(t, b"", qos=1, retain=True)
        await c.publish(f"{inst}/availability", b"", qos=1, retain=True)
        for d in cfg.displays:
            await c.publish(f"{inst}/display/{d}/availability", b"", qos=1, retain=True)
