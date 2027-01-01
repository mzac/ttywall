"""/api/v1/boards and the Boards page (#812): roles, changes through the controller, audit without free text, import."""
from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config
from ttywall.core import boards as B
from ttywall.core.state import Store

OPTIONS = {"boards": [{"id": "match", "label": "Match"}],
           "fields": [{"board": "match", "id": "home", "label": "Home"},
                      {"board": "match", "id": "name", "label": "Name", "type": "text"},
                      {"board": "match", "id": "ready", "label": "Ready", "type": "list"}]}


@pytest.fixture
async def benv():
    cfg = build_config({"plugins": [{"id": "hall", "type": "board", **OPTIONS}],
                        "pages": {"main": {"boxes": []}}, "displays": {"d": {}}})
    e = await build_env(config=cfg)
    await e.login()
    eng = B.BoardEngine(e.clock)
    eng.configure("hall", B.parse_defs("hall", OPTIONS))
    e.ctx.controller.boards = eng
    e.eng = eng
    yield e
    await e.client.close()
    e.settings.close()


def audit(env):
    return [(r["action"], r["target"]) for r in env.settings.db.query("SELECT action, target FROM audit")
            if r["action"].startswith("board_")]


async def test_list_change_undo_and_audit(benv):
    st, d = await call(benv, "get", "boards")
    assert st == 200 and d["sources"] == ["hall"] and d["boards"][0]["fields"][0]["value"] is None
    st, d = await call(benv, "post", "boards/hall/match/inc", {"field": "home"})
    assert st == 200 and d["changed"] and d["board"]["fields"][0]["value"] == 1 and d["board"]["by"] == "admin"
    await call(benv, "post", "boards/hall/match/set", {"field": "name", "value": "very secret words"})
    await call(benv, "post", "boards/hall/match/add", {"field": "ready", "value": "private row"})
    st, d = await call(benv, "post", "boards/hall/match/undo", {})
    assert st == 200 and d["board"]["fields"][2]["value"] == [] and d["board"]["undo"] == 2
    log = audit(benv)
    assert ("board_inc", "hall/match home = 1 (web)") in log and ("board_set", "hall/match name (web)") in log
    assert "secret" not in str(log) and "private" not in str(log)


async def test_import_is_a_dry_run_first(benv):
    st, d = await call(benv, "post", "boards/hall/match/import", {"field": "ready", "text": "47\n48"})
    assert st == 200 and d["dry_run"] and d["rows"] == [["47"], ["48"]] and audit(benv) == []
    st, d = await call(benv, "post", "boards/hall/match/import", {"field": "ready", "text": "47\n48", "dry_run": False})
    assert st == 200 and d["changed"] and len(audit(benv)) == 1


async def test_errors(benv):
    post = lambda path, body: call(benv, "post", path, body)  # noqa: E731
    assert (await post("boards/hall/nope/inc", {"field": "home"}))[0] == 404
    assert (await post("boards/hall/match/inc", {"field": "nope"}))[0] == 404
    assert (await post("boards/hall/match/explode", {}))[0] == 404
    assert (await post("boards/hall/match/inc", {}))[0] == 422
    assert (await post("boards/hall/match/set", {"field": "home"}))[0] == 422
    assert (await post("boards/hall/match/set", {"field": "home", "value": "many"}))[0] == 422
    assert (await post("boards/hall/match/undo", {}))[0] == 409
    assert (await post("boards/hall/match/import", {"field": "ready", "text": 3}))[0] == 422


async def test_roles(benv):
    benv.add_user("view", "viewer", "viewer password 1")
    c2 = TestClient(TestServer(benv.app))
    await c2.start_server()
    d = await benv.login("view", "viewer password 1", client=c2)
    h = {"X-CSRF-Token": d["csrf_token"]}
    assert (await c2.get("/api/v1/boards", headers=h)).status == 200
    assert (await c2.post("/api/v1/boards/hall/match/inc", json={"field": "home"}, headers=h)).status == 403
    assert (await c2.post("/api/v1/boards/hall/match/import", json={"field": "ready", "text": "1"}, headers=h)).status == 403
    html = await (await c2.get("/boards")).text()
    assert '"can_control": false' in html and '"can_admin": false' in html
    await c2.close()
    anon = TestClient(TestServer(benv.app))
    await anon.start_server()
    assert (await anon.get("/api/v1/boards")).status == 401
    for scope, want in (("read", 403), ("control", 200), ("admin", 200)):
        th = {"Authorization": "Bearer " + benv.add_token(scope, name=scope)}
        r = await anon.post("/api/v1/boards/hall/match/inc", json={"field": "home"}, headers=th)
        assert r.status == want, scope
    await anon.close()
    html = await (await benv.client.get("/boards")).text()
    assert '"can_admin": true' in html and ">Boards<" in html


def test_state_survives_a_restart():
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=None))
    s1 = Store(runtime=st)
    e1 = B.BoardEngine(state=s1.boards_state, save=s1.save_boards)
    e1.configure("hall", B.parse_defs("hall", OPTIONS))
    e1.command("hall/match", "inc", "home")
    e2 = B.BoardEngine(state=Store(runtime=st).boards_state)
    e2.configure("hall", B.parse_defs("hall", OPTIONS))
    assert e2.rows()[0]["fields"][0]["value"] == 1


async def test_scoreboard_actions(benv):
    options = {"boards": [{"id": "court", "kind": "scoreboard", "sport": "basketball"}]}
    benv.eng.configure("hall", B.parse_defs("hall", options))
    st, d = await call(benv, "post", "boards/hall/court/inc", {"field": "home_score", "value": 3})
    assert st == 200 and d["board"]["score"]["last"].startswith("+3  Home")
    st, d = await call(benv, "post", "boards/hall/court/clock", {"value": "start"})
    assert st == 200 and d["board"]["score"]["clock"]["state"] == "running"
    st, d = await call(benv, "post", "boards/hall/court/next_period", {})
    assert st == 422 and "stop the clock" in d["error"]["message"]
    st, d = await call(benv, "post", "boards/hall/court/clock", {"value": 5})
    assert st == 422
    st, d = await call(benv, "get", "boards")
    assert st == 200 and d["now"] and d["boards"][0]["score"]["sport"] == "basketball"


async def test_counter_actions(benv):
    options = {"boards": [{"id": "till", "kind": "counter"}]}
    benv.eng.configure("hall", B.parse_defs("hall", options))
    st, d = await call(benv, "post", "boards/hall/till/order", {})
    assert st == 200 and d["changed"] and d["board"]["fields"][0]["value"] == [["1"]]
    st, d = await call(benv, "post", "boards/hall/till/call", {"value": 1})
    assert st == 200 and d["board"]["counter"]["called"] == "1"
    st, d = await call(benv, "post", "boards/hall/till/call", {"value": "Alex"})
    assert st == 422 and "never a name" in d["error"]["message"]
    st, d = await call(benv, "post", "boards/hall/till/collect", {"value": 5})
    assert st == 409
    assert ("board_call", "hall/till 1 (web)") in audit(benv)
