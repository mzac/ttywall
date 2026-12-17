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
    assert r.status == 200 and len((await r.json())["references"]) == 3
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
    assert [(x["kind"], x["link"]) for x in r] == [("alert", "/alerts#overrides")]
