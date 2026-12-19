"""``GET /api/v1/facts`` (#408): the single-value facts of the configured sources, bounded, for the fact picker;
read role, nothing for sources that are not configured or not yet collected."""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core.state import Snapshot


@pytest.fixture
async def fenv():
    cfg = build_config({"plugins": [{"id": "k8s1", "type": "clock"}, {"id": "b-src", "type": "clock"},
                                    {"id": "idle", "type": "clock"}]})
    e = await build_env(config=cfg)
    await e.login()
    e.store.publish("k8s1", Snapshot(facts={"node/node1/version": "v1.33.2+k3s1", "nodes": 3, "ready": True,
                                            "long": "x" * 500, "bad key": "1", "k" * 121: "1",
                                            "targets": [{"name": "node1"}], "map": {"a": 1}, "esc": "a\x1b[2Jb"}))
    e.store.publish("b-src", Snapshot(facts={"version": "2025.1.2"}))
    e.store.publish("gone", Snapshot(facts={"version": "1"}))   # not a configured source
    yield e
    await e.client.close()
    e.settings.close()


async def test_lists_single_value_facts(fenv):
    st, d = await call(fenv, "get", "facts")
    assert st == 200
    by = {s["source"]: s for s in d["sources"]}
    assert "gone" not in by and [s["source"] for s in d["sources"]][:2] == ["b-src", "k8s1"]
    assert by["b-src"] == {"source": "b-src", "type": "clock", "facts": [{"key": "version", "value": "2025.1.2"}]}
    got = {f["key"]: f["value"] for f in by["k8s1"]["facts"]}
    assert set(got) == {"node/node1/version", "nodes", "ready", "long", "esc"}   # no lists/maps, no unusable keys
    assert got["node/node1/version"] == "v1.33.2+k3s1" and got["nodes"] == "3" and len(got["long"]) == 60
    assert "\x1b" not in got["esc"]
    assert by.get("idle", {"facts": []})["facts"] == []


async def test_roles(fenv):
    fenv.add_user("view", "viewer", "viewer-password-1")
    c2 = TestClient(TestServer(fenv.app))
    await c2.start_server()
    try:
        await fenv.login("view", "viewer-password-1", client=c2)
        assert (await c2.get("/api/v1/facts")).status == 200
    finally:
        await c2.close()
    anon = TestClient(TestServer(fenv.app))
    await anon.start_server()
    try:
        assert (await anon.get("/api/v1/facts")).status == 401
    finally:
        await anon.close()
