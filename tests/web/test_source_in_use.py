"""Issue #140: a source that pages, dashboards or alert settings use is not deleted (409 in_use)."""

from __future__ import annotations

from tests.web.test_m10 import put, wenv  # noqa: F401  (fixture)

PAGE = {"title": "Home", "grid": {"cols": 12, "rows": 12},
        "boxes": [{"widget": "clock.clock", "title": "Time", "at": [0, 0, 6, 6]}]}


def seed(e):
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.put_object("pages", "home", dict(PAGE, boxes=[{"widget": "clk.clock", "title": "Time", "at": [0, 0, 6, 6]}]),
                          actor="t")
    e.settings.put_object("dashboards", "main", {"pages": ["home"]}, actor="t")
    e.settings.set_section("rules", [{"match": {"source": "clk"}, "action": "ignore"}], actor="t")


async def test_delete_refused_with_references_then_allowed(wenv):  # noqa: F811
    e = wenv
    seed(e)
    r = await e.client.delete("/api/v1/plugins/clk", headers=e.hdr())
    assert r.status == 409
    err = (await r.json())["error"]
    assert err["code"] == "in_use"
    kinds = sorted(x["kind"] for x in err["references"])
    assert kinds == ["dashboard", "page", "rule"]
    page = next(x for x in err["references"] if x["kind"] == "page")
    assert page["id"] == "home" and page["box"] == "Time" and page["widget"] == "clk.clock"
    assert 'box "Time"' in err["message"] or "Time" in page["text"]
    r = await e.client.get("/api/v1/plugins/clk/references", headers=e.hdr())
    refs = (await r.json())["references"]
    assert r.status == 200 and len(refs) == 3
    assert sorted(x["link"] for x in refs) == ["alerts#rules", "displays#dashboards", "displays?page=home&box=1#pages"]
    assert e.settings.get_object("plugins", "clk") is not None
    e.settings.set_section("rules", [], actor="t")
    e.settings.put_object("pages", "home", {"title": "Home", "grid": {"cols": 12, "rows": 12}, "boxes": []}, actor="t")
    r = await e.client.delete("/api/v1/plugins/clk", headers=e.hdr())
    assert r.status == 200
    assert e.settings.get_object("plugins", "clk") is None


async def test_import_removing_used_source_fails_dry_run(wenv):  # noqa: F811
    e = wenv
    seed(e)
    r = await e.client.post("/api/v1/config/import", headers=e.hdr(),
                            json={"yaml": "pages:\n  home: " + str(dict(PAGE, boxes=[dict(PAGE["boxes"][0], widget="clk.clock")])).replace("'", '"') + "\n", "replace": True,
                                  "dry_run": True})
    assert r.status == 409
    assert (await r.json())["error"]["code"] == "in_use"
    assert e.settings.get_object("plugins", "clk") is not None


class _Row:
    def __init__(self, oid, doc):
        self.id, self.doc = oid, doc


class _Store:
    def __init__(self, plugins, pages, sections):
        self._o = {"plugins": [_Row(i, {"id": i, "type": t}) for i, t in plugins], "dashboards": [],
                   "pages": [_Row(i, d) for i, d in pages.items()]}
        self._s = sections

    def list_objects(self, kind, *, only_enabled=False):
        return self._o[kind]

    def get_section(self, name):
        return (self._s[name], "ui") if name in self._s else None


def test_refs_graphics_default_source_and_alert_overrides():
    from ttywall.settings.refs import source_refs

    st = _Store([("planes", "adsb"), ("planes2", "adsb")],
                {"radar": {"title": "Radar", "graphics": {"scene": "radar"}, "boxes": []}},
                {"problems": {"sources": {"planes2": {"never_flash": True}}},
                 "rules": [{"match": {"source": "plane*"}, "cap": "warn"}]})
    r = source_refs(st, "planes")  # the radar page draws the first adsb source when it names none
    assert [x["kind"] for x in r] == ["page"] and "first ADS-B source" in r[0]["text"]
    r = source_refs(st, "planes2")  # not the default; a glob rule is not a reference to one source
    assert [(x["kind"], x["link"]) for x in r] == [("alert", "alerts#overrides")]


# ---- remove_boxes (second choice of the delete dialog) ---------------------------------------------


def seed_boxes(e, extra_rule=False):
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.put_object("pages", "home", {"title": "Home", "grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "clk.clock", "title": "Time", "at": [0, 0, 6, 6]}, {"widget": "problems", "at": [6, 0, 6, 6]}]}, actor="t")
    e.settings.put_object("pages", "solo", {"grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "clk.clock", "at": [0, 0, 12, 12]}]}, actor="t")
    e.settings.put_object("dashboards", "main", {"pages": ["home", "solo"]}, actor="t")
    if extra_rule:
        e.settings.set_section("rules", [{"match": {"source": "clk"}, "action": "ignore"}], actor="t")


async def test_remove_boxes_is_one_transaction_audited_and_in_history(wenv):  # noqa: F811
    e = wenv
    seed_boxes(e)
    r = await e.client.get("/api/v1/plugins/clk/references", headers=e.hdr())
    d = await r.json()
    assert d["boxes"] == 2 and d["can_remove_boxes"] is True
    assert all(x["removable"] for x in d["references"])
    assert any(x["link"] == "displays?page=home&box=1#pages" for x in d["references"])
    rev = e.settings.revision
    r = await e.client.delete("/api/v1/plugins/clk?remove_boxes=1", headers=e.hdr())
    assert r.status == 200
    assert (await r.json()) == {"deleted": "clk", "removed_boxes": 2}
    assert e.settings.get_object("plugins", "clk") is None
    assert [b["widget"] for b in e.settings.get_object("pages", "home").doc["boxes"]] == ["problems"]
    assert e.settings.get_object("pages", "solo").doc["boxes"] == []  # an empty page stays
    assert e.settings.revision == rev + 1  # one revision
    assert "2 page boxes" in e.settings.history(1)[0]["summary"]
    audit = [dict(x) for x in e.settings.db.query("SELECT action, target FROM audit WHERE action='source_delete'")]
    assert audit and "2 boxes" in audit[-1]["target"]


async def test_remove_boxes_refuses_rules_and_changes_nothing(wenv):  # noqa: F811
    e = wenv
    seed_boxes(e, extra_rule=True)
    d = await (await e.client.get("/api/v1/plugins/clk/references", headers=e.hdr())).json()
    assert d["can_remove_boxes"] is False and d["boxes"] == 2
    r = await e.client.delete("/api/v1/plugins/clk?remove_boxes=1", headers=e.hdr())
    assert r.status == 409
    err = (await r.json())["error"]
    assert err["code"] == "in_use" and [x["kind"] for x in err["references"]] == ["rule"]
    assert e.settings.get_object("plugins", "clk") is not None
    assert len(e.settings.get_object("pages", "home").doc["boxes"]) == 2  # rolled back
    r = await e.client.delete("/api/v1/plugins/clk?remove_boxes=2", headers=e.hdr())
    assert r.status == 400


async def test_remove_boxes_refuses_a_page_managed_by_the_file(wenv):  # noqa: F811
    e = wenv
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.import_bootstrap({"pages": {"fp": {"grid": {"cols": 12, "rows": 12},
                                                   "boxes": [{"widget": "clk.clock", "at": [0, 0, 12, 12]}]}}})
    d = await (await e.client.get("/api/v1/plugins/clk/references", headers=e.hdr())).json()
    assert d["can_remove_boxes"] is False  # the dialog does not offer what the server would refuse
    assert [x["removable"] for x in d["references"]] == [False]
    assert "configuration file" in d["references"][0]["text"]
    rev = e.settings.revision
    r = await e.client.delete("/api/v1/plugins/clk?remove_boxes=1", headers=e.hdr())
    assert r.status == 409
    err = (await r.json())["error"]
    assert err["code"] == "managed_by_file" and "pages/fp" in err["message"] and "configuration file" in err["message"]
    assert e.settings.get_object("plugins", "clk") is not None
    assert len(e.settings.get_object("pages", "fp").doc["boxes"]) == 1 and e.settings.revision == rev


async def test_remove_boxes_needs_admin(env):
    env.add_user("viewer1", "viewer", "viewer-password-1")
    env.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    from aiohttp.test_utils import TestClient, TestServer

    vc = TestClient(TestServer(env.app))
    await vc.start_server()
    try:
        d = await env.login("viewer1", "viewer-password-1", client=vc)
        r = await vc.delete("/api/v1/plugins/clk?remove_boxes=1", headers={"X-CSRF-Token": d["csrf_token"]})
        assert r.status == 403
    finally:
        await vc.close()
    assert env.settings.get_object("plugins", "clk") is not None


# ---- other holders of a source id, broken references -----------------------------------------------


async def test_value_boxes_and_camera_entries_count_as_references(wenv):  # noqa: F811
    from ttywall.settings.refs import source_refs

    e = wenv
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.put_object("pages", "vals", {"grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "value", "at": [0, 0, 12, 6], "options": {"values": [{"source": "clk", "fact": "x"}, {"source": "other", "fact": "y"}]}},
        {"widget": "value", "at": [0, 6, 12, 6], "options": {"source": "other", "fact": "y"}}]}, actor="t")
    refs = source_refs(e.settings, "clk")
    assert [(r["id"], r["box_index"], r["widget"]) for r in refs] == [("vals", 0, "value")]
    e.settings.put_object("pages", "cams", {"grid": {"cols": 12, "rows": 12}, "boxes": [],
                                            "graphics": {"scene": "cameras", "cameras": ["clk/door", {"camera": "clk/back"}]}}, actor="t")
    refs = source_refs(e.settings, "clk")
    cam = [r for r in refs if r["id"] == "cams"]
    assert cam and cam[0]["removable"] is False
    d = await (await e.client.get("/api/v1/plugins/clk/references", headers=e.hdr())).json()
    assert d["can_remove_boxes"] is False  # a camera entry is not a box: edit the page


async def test_missing_sources_listed_in_system_info_and_about(wenv):  # noqa: F811
    e = wenv
    ready = (await e.client.get("/readyz")).status
    e.settings.put_object("pages", "p1", {"title": "P one", "grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "gone.table", "title": "T", "at": [0, 0, 6, 6]}, {"widget": "problems", "at": [6, 0, 6, 6]}]}, actor="t")
    d = await (await e.client.get("/api/v1/system/info", headers=e.hdr())).json()
    assert [(m["id"], m["source"], m["box_index"]) for m in d["missing_sources"]] == [("p1", "gone", 0)]
    html = await (await e.client.get("/about")).text()
    assert "1 box points at missing sources" in html
    assert 'href="displays?page=p1&amp;box=1#pages"' in html
    assert (await e.client.get("/readyz")).status == ready  # a broken box is not a readiness problem
    e.settings.put_object("plugins", "gone", {"id": "gone", "type": "clock"}, actor="t")
    d = await (await e.client.get("/api/v1/system/info", headers=e.hdr())).json()
    assert d["missing_sources"] == []
    assert "missing sources" not in await (await e.client.get("/about")).text()
