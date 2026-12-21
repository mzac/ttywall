"""``/api/v1/walls`` and the Walls page (#134)."""
from __future__ import annotations

import pytest

from tests.web.conftest import build_env
from tests.web.test_m11 import call
from ttywall.config import build_config

DOC = {"lobby": {"grid": [["a", "b"], ["c", "d"]], "bezel": {"cols": 2, "rows": 1}}}


@pytest.fixture
async def wenv():
    cfg = build_config({"pages": {"p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}, "p2": {"boxes": []}},
                        "displays": {"a": {}, "b": {}, "c": {}, "d": {}}, "walls": DOC})
    e = await build_env(config=cfg)
    e.registry.add("a", cols=40, rows=12, page="p1")
    e.registry.add("b", cols=30, rows=12, page="p1")
    await e.login()
    yield e
    await e.client.close()
    e.settings.close()


async def test_list(wenv):
    st, d = await call(wenv, "get", "walls")
    assert st == 200
    w = d["walls"][0]
    assert w["id"] == "lobby" and w["lead"] == "a" and w["connected"] == 2 and w["pages"] == ["p1", "p2"]
    assert w["size"] == {"cols": 40 + 2 + 30, "rows": 12 + 1 + 12}  # members not connected take the largest known size
    assert [m["connected"] for m in w["members"]] == [True, True, False, False]


async def test_preview_of_a_saved_and_a_draft_wall(wenv):
    st, d = await call(wenv, "post", "walls/preview", {"id": "lobby"})
    assert st == 200 and d["cols"] == 72 and d["rows"] == 25 and len(d["lines"]) == 25
    assert d["members"][1] == {"id": "b", "x": 42, "y": 0, "cols": 30, "rows": 12, "connected": True}
    st, d = await call(wenv, "post", "walls/preview", {"wall": {"grid": [["a", "b"]], "page": "p2"}})
    assert st == 200 and d["page"] == "p2" and d["cols"] == 70 and d["rows"] == 12
    for bad in ({"wall": {"grid": [["a", "zzz"]]}}, {"wall": {"grid": [["a", "b"], ["c"]]}}, {"wall": {"grid": []}},
                {"wall": {"grid": [["a"]], "page": "nope"}}):
        assert (await call(wenv, "post", "walls/preview", bad))[0] == 422, bad
    assert (await call(wenv, "post", "walls/preview", {"id": "zzz"}))[0] == 404
    assert (await call(wenv, "post", "walls/preview", {}))[0] == 400


async def test_commands_and_roles(wenv):
    assert (await call(wenv, "post", "walls/lobby/command", {"command": "screen", "on": False}))[0] == 200
    assert wenv.store.display_state("c")["screen"] is False
    assert (await call(wenv, "post", "walls/lobby/command", {"command": "page", "page": "p2"}))[0] == 200
    assert wenv.store.display_state("d")["page"] == "p2"
    assert (await call(wenv, "post", "walls/lobby/command", {"command": "page", "page": "zz"}))[0] == 422
    assert (await call(wenv, "post", "walls/lobby/command", {"command": "screen"}))[0] == 400
    assert (await call(wenv, "post", "walls/lobby/command", {"command": "bogus"}))[0] == 400
    assert (await call(wenv, "post", "walls/zzz/command", {"command": "identify"}))[0] == 404
    acts = [r["action"] for r in wenv.settings.db.query("SELECT action FROM audit")]
    assert acts.count("wall_command") == 2


async def test_fixed_page_refuses_page_commands():
    cfg = build_config({"pages": {"p1": {"boxes": []}}, "displays": {"a": {}},
                        "walls": {"w": {"grid": [["a"]], "page": "p1"}}})
    e = await build_env(config=cfg)
    await e.login()
    st, d = await call(e, "post", "walls/w/command", {"command": "next_page"})
    assert st == 409 and d["error"]["code"] == "fixed_page"
    await e.client.close()
    e.settings.close()


async def test_page_and_save_through_the_settings_section(wenv):
    r = await wenv.client.get("/walls")
    html = await r.text()
    assert r.status == 200 and "walls-data" in html and 'data-page="walls"' in html
    wenv.settings.put_object("display_configs", "a", {})  # a wall may only name displays that have a configuration
    st, d = await call(wenv, "put", "settings/walls", {"settings": {"w2": {"grid": [["a"]]}}})
    assert st == 200 and "w2" in d["settings"]
