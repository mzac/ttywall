"""/api/v1/timers and the Timers page (#105): roles, commands through the controller, audit, errors."""
from __future__ import annotations

import pytest

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core import timers as T
from ttywall.core.state import Store

TIMERS = [{"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m"},
          {"id": "launch", "kind": "countdown", "target": "2040-01-01 00:00"}]


@pytest.fixture
async def tenv():
    cfg = build_config({"plugins": [{"id": "tm", "type": "timer", "timers": TIMERS}],
                        "pages": {"main": {"boxes": []}}, "displays": {"d": {}}})
    e = await build_env(config=cfg)
    await e.login()
    eng = T.TimerEngine(e.clock)
    eng.configure("tm", T.parse_defs("tm", {"timers": TIMERS}))
    e.ctx.controller.timers = eng
    e.eng = eng
    yield e
    await e.client.close()
    e.settings.close()


async def test_list_and_commands(tenv):
    st, d = await call(tenv, "get", "timers")
    assert st == 200 and d["sources"] == ["tm"]
    by = {t["key"]: t for t in d["timers"]}
    assert by["tm/tea"]["state"] == "idle" and by["tm/tea"]["text"] == "05:00" and "start" in by["tm/tea"]["actions"]
    assert by["tm/launch"]["actions"] == []
    st, _ = await call(tenv, "post", "timers/tm/tea/start", {})
    assert st == 200
    tenv.clock.t += 100
    st, d = await call(tenv, "get", "timers")
    tea = next(t for t in d["timers"] if t["id"] == "tea")
    assert tea["state"] == "running" and tea["text"] == "03:20" and tea["by"] == "web (admin)"
    assert (await call(tenv, "post", "timers/tm/tea/pause", {}))[0] == 200
    assert (await call(tenv, "post", "timers/tm/tea/add", {"seconds": 60}))[0] == 200
    assert (await call(tenv, "post", "timers/tm/tea/resume", {}))[0] == 200
    assert (await call(tenv, "post", "timers/tm/tea/label", {"label": "Green tea"}))[0] == 200
    st, d = await call(tenv, "get", "timers")
    assert next(t for t in d["timers"] if t["id"] == "tea")["label"] == "Green tea"
    actions = [r["action"] for r in tenv.settings.db.query("SELECT action FROM audit")]
    assert actions.count("timer_command") == 5


async def test_errors(tenv):
    assert (await call(tenv, "post", "timers/tm/tea/pause", {}))[0] == 409          # not running
    assert (await call(tenv, "post", "timers/tm/nope/start", {}))[0] == 404
    assert (await call(tenv, "post", "timers/tm/tea/explode", {}))[0] == 400
    assert (await call(tenv, "post", "timers/tm/launch/start", {}))[0] == 400
    assert (await call(tenv, "post", "timers/tm/tea/start", {"seconds": "soon"}))[0] == 422
    assert (await call(tenv, "post", "timers/quick", {"label": "x"}))[0] == 400


async def test_quick_timer(tenv):
    st, d = await call(tenv, "post", "timers/quick", {"label": "Pasta", "minutes": 12})
    assert st == 201 and d["key"] == "tm/q1"
    st, d = await call(tenv, "get", "timers")
    q = next(t for t in d["timers"] if t["quick"])
    assert q["label"] == "Pasta" and q["text"] == "12:00" and q["by"] == "web (admin)"
    assert (await call(tenv, "post", "timers/tm/q1/cancel", {}))[0] == 200
    assert not [t for t in (await call(tenv, "get", "timers"))[1]["timers"] if t["quick"]]


async def test_roles_and_page(tenv):
    tenv.add_user("view", "viewer", "viewer password 1")
    from aiohttp.test_utils import TestClient, TestServer

    c2 = TestClient(TestServer(tenv.app))
    await c2.start_server()
    d = await tenv.login("view", "viewer password 1", client=c2)
    h = {"X-CSRF-Token": d["csrf_token"]}
    assert (await c2.get("/api/v1/timers", headers=h)).status == 200
    assert (await c2.post("/api/v1/timers/tm/tea/start", json={}, headers=h)).status == 200   # viewers may control
    tok = tenv.add_token("read")
    th = {"Authorization": "Bearer " + tok}
    assert (await c2.get("/api/v1/timers", headers=th)).status == 200
    assert (await c2.post("/api/v1/timers/tm/tea/cancel", json={}, headers=th)).status == 403   # a read token may not
    r = await c2.get("/timers")
    assert r.status == 200 and "timers-data" in await r.text()
    assert (await c2.get("/api/v1/timers")).status == 200
    await c2.close()
    anon = TestClient(TestServer(tenv.app))
    await anon.start_server()
    assert (await anon.get("/api/v1/timers")).status == 401
    assert (await anon.get("/timers", allow_redirects=False)).status in (302, 401)
    await anon.close()
    r = await tenv.client.get("/timers")
    html = await r.text()
    assert '"can_admin": true' in html and ">Timers<" in html


def test_state_survives_a_restart():
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=None))
    clk = [1000.0]
    s1 = Store(runtime=st, clock=lambda: clk[0])
    e1 = T.TimerEngine(lambda: clk[0], state=s1.timers_state, save=s1.save_timers)
    e1.configure("tm", T.parse_defs("tm", {"timers": TIMERS}))
    e1.command("tm/tea", "start")
    clk[0] += 60
    s2 = Store(runtime=st, clock=lambda: clk[0])      # a new process reading the same database
    e2 = T.TimerEngine(lambda: clk[0], state=s2.timers_state, save=s2.save_timers)
    e2.configure("tm", T.parse_defs("tm", {"timers": TIMERS}))
    assert T.describe(e2.row(e2.get("tm/tea")), clk[0])["value"] == 240
    st.close()


async def test_viewer_menu_and_where_shown(tenv):
    """#204: a viewer gets the menu without the definitions; the page says which boxes show the timers."""
    tenv.add_user("view", "viewer", "viewer password 1")
    from aiohttp.test_utils import TestClient, TestServer

    c2 = TestClient(TestServer(tenv.app))
    await c2.start_server()
    await tenv.login("view", "viewer password 1", client=c2)
    html = await (await c2.get("/timers")).text()
    await c2.close()
    assert 'data-tab="running"' in html and 'data-tab="quick"' in html and 'data-tab="ha"' in html
    assert 'data-tab="countdowns"' not in html and 'id="def-box"' not in html
    html = await (await tenv.client.get("/timers")).text()
    assert 'data-tab="countdowns"' in html and 'id="def-box"' in html and '"boxes": []' in html


async def test_boxes_and_home_assistant_rows_on_the_page():
    """#204: the page carries the timer boxes with their displays, and the rows of the homeassistant sources."""
    import json
    import re

    from ttywall.plugin_api import Snapshot

    e = await build_env(config=build_config({
        "plugins": [{"id": "tm", "type": "timer", "timers": TIMERS},
                    {"id": "ha", "type": "homeassistant", "url": "http://ha.example.com:8123"}],
        "pages": {"one": {"boxes": [{"widget": "tm.big", "at": [0, 0, 6, 6], "options": {"timers": ["tea"]}},
                                    {"widget": "tm.list", "at": [6, 0, 6, 6], "options": {"from": ["ha"], "own": False}},
                                    {"widget": "problems", "at": [0, 6, 12, 6]}]},
                  "two": {"boxes": []}},
        "displays": {"hall": {"pages": ["one"]}, "desk": {"pages": ["two"]}}}))
    try:
        await e.login()
        e.ctx.store.publish("ha", Snapshot(items=[], facts={"timers": [
            {"id": "timer.oven", "label": "Oven", "kind": "timer", "state": "paused", "remaining": 90}]}))
        html = await (await e.client.get("/timers")).text()
        data = json.loads(re.search(r'id="timers-data">(.*?)</script>', html, re.S).group(1))
        assert [(b["widget"], b["timers"], b["from"], b["own"], b["displays"]) for b in data["boxes"]] == [
            ("big", ["tea"], [], True, ["hall"]), ("list", [], ["ha"], False, ["hall"])]
        assert data["ha"] == [{"source": "ha", "rows": [{"id": "timer.oven", "label": "Oven", "kind": "timer",
                                                         "state": "paused", "end": None, "remaining": 90}]}]
    finally:
        await e.client.close()
        e.settings.close()
