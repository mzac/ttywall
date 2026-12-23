"""``/api/v1/templates`` (#144): list with candidates, instantiate, dry run, wrong types, name in use, read-only, roles."""
from __future__ import annotations

import pytest

from tests.web.conftest import build_env
from tests.web.test_m11 import call


@pytest.fixture
async def tenv():
    e = await build_env()
    await e.login()
    e.settings.put_object("plugins", "wx", {"id": "wx", "type": "weather"})
    e.settings.put_object("plugins", "hz", {"id": "hz", "type": "hazards"})
    yield e
    await e.client.close()
    e.settings.close()


async def test_list_names_the_candidates_of_each_role(tenv):
    st, d = await call(tenv, "get", "templates")
    assert st == 200 and d["readonly"] is False
    t = next(t for t in d["templates"] if t["id"] == "weather")
    cands = {r["role"]: [c["id"] for c in r["candidates"]] for r in t["roles"]}
    assert cands == {"weather": ["wx"], "station": [], "hazards": ["hz"], "indoor": [], "outdoor": []}


async def test_dry_run_then_create_then_name_in_use(tenv):
    body = {"roles": {"weather": "wx", "hazards": "hz", "station": None}, "name": "wall"}
    st, d = await call(tenv, "post", "templates/weather/instantiate", {**body, "dry_run": True})
    assert st == 200 and d["dry_run"] and "wall" in d["dashboards"]
    assert tenv.settings.get_object("dashboards", "wall") is None
    st, d = await call(tenv, "post", "templates/weather/instantiate", body)
    assert st == 201 and set(d["pages"]) <= {"wall-now", "wall-hours", "wall-days", "wall-charts", "wall-around"}
    dash = tenv.settings.get_object("dashboards", "wall")
    assert dash is not None and dash.origin == "ui" and dash.doc["pages"] == d["pages"]
    page = tenv.settings.get_object("pages", d["pages"][0])
    assert "@" not in repr(page.doc) and "wf" not in repr(page.doc)
    st, d = await call(tenv, "post", "templates/weather/instantiate", body)
    assert st == 409 and d["error"]["field"] == "name"


@pytest.mark.parametrize("body,status", [
    ({"roles": {"weather": "hz"}}, 422),             # wrong type for the role
    ({"roles": {"weather": "nope"}}, 422),           # no such source
    ({"roles": {}}, 422),                            # nothing chosen
    ({"roles": {"moon": "wx"}}, 422),                # unknown role
    ({"roles": {"weather": "wx"}, "name": "a b"}, 422),
    ({"roles": {"weather": "wx"}, "name": "x" * 60}, 422),   # page names would pass 64 characters
    ({"roles": ["wx"]}, 400),
])
async def test_bad_requests(tenv, body, status):
    st, _ = await call(tenv, "post", "templates/weather/instantiate", body)
    assert st == status


async def test_unknown_template_and_readonly(tenv):
    assert (await call(tenv, "post", "templates/nope/instantiate", {"roles": {"weather": "wx"}}))[0] == 404
    tenv.ctx.readonly = True
    st, d = await call(tenv, "get", "templates")
    assert st == 200 and d["readonly"] is True
    assert (await call(tenv, "post", "templates/weather/instantiate", {"roles": {"weather": "wx"}}))[0] == 409


async def test_viewer_cannot_use_templates(tenv):
    tenv.add_user("eve", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer
    c2 = TestClient(TestServer(tenv.app))
    await c2.start_server()
    try:
        d = await tenv.login("eve", "viewer-password-1", client=c2)
        assert (await c2.get("/api/v1/templates")).status == 403
        r = await c2.post("/api/v1/templates/weather/instantiate", json={"roles": {"weather": "wx"}},
                          headers={"X-CSRF-Token": d["csrf_token"]})
        assert r.status == 403
    finally:
        await c2.close()


async def test_a_sensor_role_offers_the_temperature_sensors_the_source_published(tenv):
    from ttywall.core.state import Snapshot

    tenv.settings.put_object("plugins", "ha", {"id": "ha", "type": "homeassistant", "url": "http://ha.example.com:8123"})
    tenv.ctx.store.register_source("ha", 60)
    tenv.ctx.store.publish("ha", Snapshot(facts={
        "entity/sensor.hall/class": "temperature", "entity/sensor.hall/name": "Hall",
        "entity/sensor.damp/class": "humidity", "entity/climate.a/class": "temperature"}))
    _, d = await call(tenv, "get", "templates")
    t = next(t for t in d["templates"] if t["id"] == "weather")
    role = next(r for r in t["roles"] if r["role"] == "indoor")
    assert role["kind"] == "entity"
    assert [(c["id"], c["label"]) for c in role["candidates"]] == [("ha/sensor.hall", "Hall (ha)")]
    st, d = await call(tenv, "post", "templates/weather/instantiate",
                       {"roles": {"weather": "wx", "indoor": "ha/sensor.hall"}, "name": "in"})
    assert st == 201
    around = tenv.settings.get_object("pages", "in-around").doc
    value = next(b for b in around["boxes"] if b["widget"] == "value")
    assert [v["source"] for v in value["options"]["values"]] == ["ha", "wx"]


@pytest.mark.parametrize("indoor", ["wx/sensor.hall", "ha", "ha/light.x", "nope/sensor.a"])
async def test_a_bad_sensor_is_refused(tenv, indoor):
    tenv.settings.put_object("plugins", "ha", {"id": "ha", "type": "homeassistant", "url": "http://ha.example.com:8123"})
    st, _ = await call(tenv, "post", "templates/weather/instantiate", {"roles": {"indoor": indoor}})
    assert st == 422


async def test_air_quality_box_follows_the_source_option_and_graphics_pages_save(tenv):
    tenv.settings.put_object("plugins", "aq", {"id": "aq", "type": "weather", "air_quality": True})
    for sid, name, boxes in (("wx", "a", 0), ("aq", "b", 1)):
        st, _ = await call(tenv, "post", "templates/weather/instantiate", {"roles": {"weather": sid}, "name": name})
        assert st == 201
        page = tenv.settings.get_object("pages", f"{name}-around").doc
        assert sum(b["widget"] == "air_quality" for b in page["boxes"]) == boxes
    st, d = await call(tenv, "post", "templates/weather-graphics/instantiate", {"roles": {"weather": "wx"}, "name": "g"})
    assert st == 201 and d["pages"] == ["g-dashboard"]
    g = tenv.settings.get_object("pages", "g-dashboard").doc["graphics"]
    assert g == {"scene": "weather", "style": "dashboard", "source": "wx", "forecast": "wx"}
