from __future__ import annotations

import json

from aiohttp.test_utils import TestClient, TestServer

from ttywall.control.http import build_state, make_app
from ttywall.control.metrics import Metrics
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, SourceState, Store

from .helpers import FakeRegistry, make_config


async def _client(cfg, store, reg, metrics):
    c = TestClient(TestServer(make_app(cfg, store, reg, metrics)))
    await c.start_server()
    return c


async def test_livez_readyz(clock):
    store = Store(clock=clock)
    c = await _client(make_config(), store, None, Metrics())
    try:
        assert (await c.get("/livez")).status == 200
        assert (await c.get("/readyz")).status == 200
        # sources that have not reported never hold readiness back (3.8)
        store.register_source("icinga", 30)
        assert (await c.get("/readyz")).status == 200
        assert build_state(make_config(), store, None)["starting_sources"] == ["icinga"]
        store.set_source_status("icinga", SourceState.FAILED, last_error="boom")
        assert build_state(make_config(), store, None)["starting_sources"] == []  # failed: no longer "starting"
        # without a web context only probes and metrics are served: /api/state is behind the sign-in (M7)
        assert (await c.get("/api/state")).status == 404
    finally:
        await c.close()


async def test_probes_follow_callbacks(clock):
    store = Store(clock=clock)
    state = {"ready": "ssh not listening", "alive": None}
    app = make_app(make_config(), store, None, Metrics(),
                   ready=lambda: state["ready"], alive=lambda: state["alive"])
    c = TestClient(TestServer(app))
    await c.start_server()
    try:
        r = await c.get("/readyz")
        assert r.status == 503 and "ssh" in await r.text()
        state["ready"] = None
        assert (await c.get("/readyz")).status == 200
        state["alive"] = "render loop stalled"
        assert (await c.get("/livez")).status == 503
    finally:
        await c.close()


async def test_metrics(clock):
    store = Store(clock=clock)
    store.publish("a", Snapshot(items=[Item("x", "t", Severity.CRIT)]))
    m = Metrics()
    m.gauge("ttywall_mqtt_connected").set(1)
    c = await _client(make_config(), store, None, m)
    try:
        r = await c.get("/metrics")
        assert r.headers["Content-Type"].startswith("text/plain; version=0.0.4")
        body = await r.text()
        assert "ttywall_mqtt_connected 1" in body
        assert 'ttywall_source_up{source="a"} 1' in body
        assert 'ttywall_problems{severity="crit",acked="false"} 1' in body
        assert "ttywall_build_info" in body
    finally:
        await c.close()


async def test_api_state_shape_and_no_secrets(clock, tmp_path, monkeypatch):
    pw = tmp_path / "mqpw"
    pw.write_text("hunter2-file-secret\n")
    monkeypatch.setenv("MQ_PW", "hunter2-env-secret")
    cfg = make_config(password_file=str(pw), username="mquser-literal")
    store = Store(clock=clock)
    store.publish("a", Snapshot(items=[Item("x", "disk full", Severity.WARN, "details")]))
    from tests.web.conftest import build_env

    e = await build_env(config=cfg)
    e.store.publish("a", Snapshot(items=[Item("x", "disk full", Severity.WARN, "details")]))
    e.registry.add("desk-1", page="net", status={"screen": "on"})
    c = e.client
    try:
        assert (await c.get("/api/state")).status == 401  # behind the sign-in
        await e.login()
        r = await c.get("/api/state")
        assert r.status == 200
        raw = await r.text()
        d = json.loads(raw)
        assert set(d) == {"version", "now", "starting_sources", "counts", "muted_until", "flashing_enabled", "sources",
                          "problems", "displays", "mqtt"}
        assert d["sources"][0]["id"] == "a" and d["sources"][0]["items"] == 1
        assert d["problems"][0]["severity"] == "warn" and d["problems"][0]["key"] == "a|x"
        disp = {x["id"]: x for x in d["displays"]}
        assert disp["desk-1"]["connected"] and disp["desk-1"]["page"] == "net"
        assert not disp["wall.2"]["connected"]

        # walk the JSON: no configured secret / credential / key value appears anywhere
        secrets = ["hunter2-file-secret", "hunter2-env-secret", "mquser-literal", str(pw),
                   "AAAAC3NzaC1lZDI1NTE5", "192.0.2.10"]
        strings: list[str] = []

        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    strings.append(str(k))
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
            else:
                strings.append(str(o))

        walk(d)
        for s in secrets:
            assert not any(s in x for x in strings), s
            assert s not in raw
    finally:
        await c.close()
        e.settings.close()
