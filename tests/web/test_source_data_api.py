"""``GET /api/v1/plugins/<id>/data`` (#550): what a source publishes now, read role, sanitised and bounded."""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core.state import Item, Severity, Snapshot


@pytest.fixture
async def denv():
    cfg = build_config({"plugins": [{"id": "node1-ups", "type": "clock"}, {"id": "idle", "type": "clock"}]})
    e = await build_env(config=cfg)
    await e.login()
    e.store.publish("node1-ups", Snapshot(
        items=[Item(key="ups-rack", title="on line", severity=Severity.WARN, detail="x\x1b[2J"),
               Item(key="ups-b", title="fine")],
        facts={"battery_charge": 100, "map": {"a": 1}, "esc": "a\x1b[2Jb"}))
    yield e
    await e.client.close()
    e.settings.close()


async def test_data(denv):
    st, d = await call(denv, "get", "plugins/node1-ups/data")
    assert st == 200 and d["id"] == "node1-ups" and d["type"] == "clock" and d["state"] == "fresh"
    assert {i["key"]: i["acked"] for i in d["items"]} == {"ups-rack": False, "ups-b": False}
    assert "\x1b" not in str(d["items"]) and "\x1b" not in str(d["facts"])
    f = {x["key"]: x["value"] for x in d["facts"]}
    assert f["battery_charge"] == "100" and f["map"] == '{"a": 1}' and d["pages"] == []
    assert d["interval"] > 0 and d["series"] == []


async def test_ack_is_reported(denv):
    st, _ = await call(denv, "post", "problems/ack", {"keys": [p.key for p in denv.store.problems()]})
    st, d = await call(denv, "get", "plugins/node1-ups/data")
    assert {i["key"]: i["acked"] for i in d["items"]}["ups-rack"] is True


async def test_unknown_and_viewer(denv):
    st, _ = await call(denv, "get", "plugins/nope/data")
    assert st == 404
    denv.add_user("view", "viewer", "viewer-password-1")
    c2 = TestClient(TestServer(denv.app))
    await c2.start_server()
    try:
        r = await c2.post("/api/v1/auth/login", json={"username": "view", "password": "viewer-password-1"})
        assert r.status == 200
        assert (await c2.get("/api/v1/plugins/node1-ups/data")).status == 200
    finally:
        await c2.close()


async def test_series_and_pages(denv):
    from ttywall.core.state import Series
    denv.store.publish("node1-ups", Snapshot(series=(Series(name="load", unit="%", points=tuple((float(t), float(t)) for t in range(1, 201))),),
                                             partial=True))
    denv.settings.put_object("pages", "ups", {"grid": {"cols": 12, "rows": 12},
                                              "boxes": [{"widget": "node1-ups.clock", "at": [0, 0, 12, 12]}]}, actor="t")
    st, d = await call(denv, "get", "plugins/node1-ups/data")
    assert st == 200 and d["pages"] == ["ups"]
    s = d["series"][0]
    assert s["name"] == "load" and s["unit"] == "%" and s["count"] == 200 and len(s["points"]) == 60
    assert s["points"][0] == 1.0 and s["latest"] == 200.0
    from tests.web.test_openapi_conformance import check
    from ttywall.web.openapi_schemas import RESPONSES
    assert not check(d, RESPONSES["GET /plugins/{id}/data"][1])
