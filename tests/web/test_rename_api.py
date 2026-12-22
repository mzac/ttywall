"""#230: the rename routes, and the runtime state that moves with a name."""

from __future__ import annotations

from tests.web.test_m10 import wenv  # noqa: F401  (fixture)
from ttywall.core.renamestate import move_runtime
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store


async def test_rename_source_api(wenv):  # noqa: F811
    e = wenv
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.put_object("pages", "home", {"boxes": [{"widget": "clk.clock", "at": [0, 0, 6, 6]}]}, actor="t")
    url = "/api/v1/plugins/clk/rename"
    r = await e.client.post(url, headers=e.hdr(), json={"to": "wall", "dry_run": True})
    assert r.status == 200, await r.text()
    assert (await r.json())["updated"] == ["pages/home"]
    assert e.settings.get_object("plugins", "clk") is not None
    r = await e.client.post(url, headers=e.hdr(), json={"to": "has space"})
    assert r.status == 422
    r = await e.client.post(url, headers=e.hdr(), json={"to": "self"})
    assert r.status == 409 and (await r.json())["error"]["code"] == "exists"
    r = await e.client.post(url, headers=e.hdr(), json={"to": "wall"})
    assert r.status == 200 and (await r.json())["id"] == "wall"
    assert e.settings.get_object("pages", "home").doc["boxes"][0]["widget"] == "wall.clock"
    r = await e.client.post(url, headers=e.hdr(), json={"to": "again"})
    assert r.status == 404


async def test_acks_and_history_follow_a_rename_and_its_revert(wenv):  # noqa: F811
    e = wenv
    # nothing listens there: the source keeps the items it has
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "homeassistant", "url": "http://127.0.0.1:9",
                                             "entities": ["sensor.example"]}, actor="t")
    await e.ctx.reapply("t")
    rev = e.settings.revision
    e.store.publish("clk", Snapshot(items=(Item("k", "K", Severity.CRIT),)))
    e.store.sweep_stale()
    assert e.store.ack("clk|k")
    r = await e.client.post("/api/v1/plugins/clk/rename", headers=e.hdr(), json={"to": "wall"})
    assert r.status == 200, await r.text()
    assert "wall|k" in e.store._acks and "clk" not in e.store.source_ids()
    assert "wall" in e.store.timeline.sources() and "clk" not in e.store.timeline.sources()
    r = await e.client.post(f"/api/v1/config/history/{rev}/revert", headers=e.hdr(), json={})
    assert r.status == 200, await r.text()
    assert "clk|k" in e.store._acks and "wall" not in e.store.source_ids()
    assert "clk" in e.store.timeline.sources()


async def test_file_managed_is_409(wenv):  # noqa: F811
    e = wenv
    e.settings.import_bootstrap({"plugins": [{"id": "fc", "type": "clock"}]})
    r = await e.client.post("/api/v1/plugins/fc/rename", headers=e.hdr(), json={"to": "x"})
    assert r.status == 409 and (await r.json())["error"]["code"] == "managed_by_file"


def test_runtime_state_moves(clock):
    st = Store(clock=clock)
    st.register_source("old", 30)
    st.publish("old", Snapshot(items=(Item("k", "K", Severity.CRIT),), facts={"f": 1}))
    st.set_plugin_state("old", {"a": 1})
    assert st.ack("old|k")
    st.set_display_state("tv", dashboard="d1", theme="t1", by="schedule s1")
    st.messages.post("hi", target="dashboard:d1", by="t", origin="api")

    move_runtime("plugins", "old", "new", store=st)
    st.remove_source("old")  # what the scheduler then does
    move_runtime("dashboards", "d1", "d2", store=st)
    move_runtime("themes", "t1", "t2", store=st)
    move_runtime("schedules", "s1", "s2", store=st)

    assert st.source_ids() == ["new"] and st.fact("new", "f") == 1
    assert st.get_plugin_state("new") == {"a": 1}
    assert [(p.key, p.acked) for p in st.problems()] == [("new|k", True)]
    assert st.timeline.sources() == ["new"]
    assert st.display_state("tv")["dashboard"] == "d2" and st.display_state("tv")["theme"] == "t2"
    assert st.display_prov("tv")["theme"]["by"] == "schedule s2"
    assert [m["target"] for m in st.messages.to_doc()] == ["dashboard:d2"]
