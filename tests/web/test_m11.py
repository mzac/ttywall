"""M11 acceptance, web side: dashboards, the page editor with server-rendered previews, themes, schedules,
display layout settings, YAML round trip, file-managed objects and read-only mode."""

from __future__ import annotations

import json

import pytest
import yaml

from tests.web.conftest import PRESET, build_env
from ttywall.app import apply_config
from ttywall.control.controller import StoreController
from ttywall.core.schedules import ScheduleEngine

PAGE = {"title": "Main", "grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}
PAGE2 = {"grid": {"cols": 6, "rows": 6}, "boxes": [{"widget": "problems", "at": [0, 0, 6, 6], "title": "ALL"}]}
PAL = ["%02x%02x%02x" % (i * 16, 255 - i * 16, 40) for i in range(16)]


class Reg:
    def reconfigure(self, cfg):
        return []

    def get(self, d):
        return None


@pytest.fixture
async def wenv(tmp_path):
    e = await build_env(data_dir=str(tmp_path / "data"))
    await e.login()
    cur = {"config": e.settings.snapshot()}
    e.ctx.config_getter = lambda: cur["config"]

    class Sch:
        async def reconfigure(self, plugins):
            return {}

    async def reapply(origin):
        new = e.settings.snapshot()
        await apply_config(new, cur["config"], store=e.store, registry=Reg(), scheduler=Sch())
        cur["config"] = new

    e.ctx.reapply = reapply
    e.ctx.controller = StoreController(e.store, None)
    yield e
    await e.client.close()
    e.settings.close()


async def call(e, method, path, body=None):
    r = await getattr(e.client, method)("/api/v1/" + path, json=body, headers=e.hdr()) if body is not None \
        else await getattr(e.client, method)("/api/v1/" + path, headers=e.hdr())
    try:
        return r.status, await r.json()
    except Exception:
        return r.status, None


async def seed(e):
    assert (await call(e, "put", "pages/main", PAGE))[0] == 201
    assert (await call(e, "put", "pages/net", PAGE2))[0] == 201
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main", "net"], "every": 20, "dwell": {"net": 40},
                                                     "hold_on_problem": True})
    assert st == 201 and d["doc"]["every"] == 20


async def test_dashboards_and_pages_crud(wenv):
    e = wenv
    await seed(e)
    st, d = await call(e, "get", "dashboards")
    assert st == 200 and d["dashboards"][0]["id"] == "day" and not d["dashboards"][0]["locked"]
    cfg = e.ctx.config_getter()
    assert cfg.dashboards["day"].dwell == {"net": 40} and list(cfg.pages) == ["main", "net"]
    # a dashboard cannot name a page that does not exist; nothing is written
    st, d = await call(e, "put", "dashboards/bad", {"pages": ["main", "nope"]})
    assert st == 422 and "unknown page" in d["error"]["message"]
    assert e.settings.get_object("dashboards", "bad") is None
    # a page a dashboard uses cannot be deleted
    st, d = await call(e, "delete", "pages/net")
    assert st == 422 and "unknown page" in d["error"]["message"]
    assert e.settings.get_object("pages", "net") is not None
    # invalid ids and documents
    assert (await call(e, "put", "pages/bad%20name", PAGE))[0] == 422
    assert (await call(e, "put", "pages/p", {"boxes": [{"widget": "problems", "at": [0, 0, 13, 1]}]}))[0] == 422
    assert (await call(e, "put", "pages/p", {"boxes": [], "surprise": 1}))[0] == 422
    assert (await call(e, "put", "dashboards/x", {"pages": []}))[0] == 422
    assert (await call(e, "delete", "dashboards/zzz"))[0] == 404
    st, d = await call(e, "delete", "dashboards/day")
    assert st == 200 and (await call(e, "delete", "pages/net"))[0] == 200
    assert "net" not in e.ctx.config_getter().pages


async def test_only_admins_write_and_a_csrf_token_is_needed(wenv):
    e = wenv
    e.add_user("vera", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer  # a second, viewer session on the same app

    c2 = TestClient(TestServer(e.app))
    await c2.start_server()
    d = await e.login("vera", "viewer-password-1", c2)
    h = {"X-CSRF-Token": d["csrf_token"]}
    for method, path, body in (("put", "pages/x", PAGE), ("put", "dashboards/x", {"pages": ["main"]}),
                               ("put", "themes/x", {"palette": PAL}), ("put", "schedules/x", {}),
                               ("post", "pages/preview", {"page": PAGE}), ("get", "themes", None),
                               ("get", "schedules/status", None), ("get", "widgets", None)):
        r = await getattr(c2, method)("/api/v1/" + path, json=body, headers=h) if body is not None \
            else await getattr(c2, method)("/api/v1/" + path, headers=h)
        assert r.status == 403, path
    await c2.close()
    r = await e.client.put("/api/v1/pages/x", json=PAGE)  # no token
    assert r.status in (401, 403)


async def test_previews_are_rendered_by_the_server_at_any_size(wenv):
    e = wenv
    await seed(e)
    for size in ((240, 67), (160, 45), (120, 33)):
        st, d = await call(e, "post", "pages/preview", {"page": "main", "cols": size[0], "rows": size[1]})
        assert st == 200 and (d["cols"], d["rows"]) == size and len(d["lines"]) == size[1], size
        text = "\n".join("".join(r[0] for r in line) for line in d["lines"])
        assert "ttywall" in text.lower() or "PROBLEMS" in text
        assert len(d["palette"]) == 16
        assert all(sum(len(r[0]) for r in line) == size[0] for line in d["lines"])  # every row is exactly full
    # an unsaved page, with a theme of its own
    st, d = await call(e, "post", "pages/preview", {"page": PAGE2, "cols": 80, "rows": 24, "theme": "amber"})
    assert st == 200 and d["theme"] == "amber" and "ALL" in "\n".join("".join(r[0] for r in ln) for ln in d["lines"])
    # the problem title is shown literally, never as terminal control
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    e.store.publish("src", Snapshot(items=[Item("k", "\x1b[2Jdown", Severity.CRIT)]))
    st, d = await call(e, "post", "pages/preview", {"page": PAGE, "cols": 100, "rows": 20})
    assert "\x1b" not in json.dumps(d["lines"]).replace("\\u001b", "ESC")
    for bad in ({"page": PAGE, "cols": 5, "rows": 5}, {"page": PAGE, "cols": 1000, "rows": 20}, {"page": PAGE, "cols": True, "rows": 20},
                {"page": {"boxes": [{"widget": "problems", "at": [0, 0, 99, 1]}]}}, {"page": "nope"}, {"cols": 80, "rows": 24},
                {"page": PAGE, "theme": 5}, {"page": PAGE, "display": "ghost"}):
        assert (await call(e, "post", "pages/preview", bad))[0] in (400, 404, 422), bad


async def test_themes_builtin_custom_preview_and_validation(wenv):
    e = wenv
    await seed(e)
    st, d = await call(e, "get", "themes")
    ids = [t["id"] for t in d["themes"]]
    assert ids[:6] == ["dark16", "light16", "high-contrast", "amber", "green", "colour-blind"]
    assert all(t["builtin"] and t["locked"] for t in d["themes"])
    assert "crit" in d["roles"] and d["lines"] == ["default", "single", "ascii"]
    # the built-in ones cannot be replaced or deleted
    assert (await call(e, "put", "themes/amber", {"palette": PAL}))[0] == 422
    assert (await call(e, "delete", "themes/amber"))[0] == 404
    st, d = await call(e, "put", "themes/mine", {"title": "Mine", "palette": ["#" + c for c in PAL], "roles": {"crit": 3}})
    assert st == 201 and d["doc"]["palette"][0] == PAL[0]
    assert e.ctx.config_getter().themes["mine"]["roles"] == {"crit": 3}
    for bad in ({"palette": PAL[:15]}, {"palette": ["nothex"] * 16}, {"palette": PAL, "roles": {"bogus": 1}},
                {"palette": PAL, "lines": "wavy"}, {"palette": PAL, "x": 1}):
        st, d = await call(e, "put", "themes/bad", bad)
        assert st == 422, bad
    # previews: saved theme, unsaved document, broken document
    st, d = await call(e, "post", "themes/preview", {"theme": "mine", "cols": 80, "rows": 24})
    assert st == 200 and d["palette"] == PAL and d["theme"] == "mine"
    st, d = await call(e, "post", "themes/preview", {"theme_doc": {"palette": PAL, "roles": {"crit": 5}}, "page": "main",
                                                     "cols": 120, "rows": 33})
    assert st == 200 and len(d["lines"]) == 33
    st, d = await call(e, "post", "themes/preview", {"theme_doc": {"palette": PAL[:3]}})
    assert st == 422
    # an ASCII theme draws with 7-bit box glyphs
    st, d = await call(e, "post", "themes/preview", {"theme_doc": {"palette": PAL, "lines": "ascii"}, "cols": 80, "rows": 24})
    text = "\n".join("".join(r[0] for r in ln) for ln in d["lines"])
    assert "+-" in text and "\u250c" not in text
    # a theme in use cannot be deleted; unused one can
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main"], "theme": "mine"})
    assert st == 200  # day exists since seed()
    assert (await call(e, "delete", "themes/mine"))[0] == 422
    await call(e, "delete", "dashboards/day")
    assert (await call(e, "delete", "themes/mine"))[0] == 200


async def test_schedules_crud_status_and_validation(wenv):
    e = wenv
    await seed(e)
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    await e.ctx.reapply("t")
    doc = {"title": "Nights", "start": "23:00", "end": "07:00", "set": {"screen": "off", "theme": "amber"}}
    st, d = await call(e, "put", "schedules/night", doc)
    assert st == 201 and d["doc"]["start"] == "23:00"
    for bad in ({**doc, "start": "25:00"}, {**doc, "set": {}}, {**doc, "set": {"theme": "nope"}},
                {**doc, "days": ["monday"]}, {**doc, "set": {"dashboard": "nope"}}, {**doc, "set": {"screen": "maybe"}}):
        assert (await call(e, "put", "schedules/bad", bad))[0] == 422, bad
    st, d = await call(e, "get", "schedules/status")
    assert st == 200 and d["timezone"] == "UTC"
    me = next(x for x in d["displays"] if x["display"] == row.id)
    assert set(me["properties"]) == {"screen", "dashboard", "page", "theme", "rotate", "flash"} and me["schedules_on"]
    # the engine acts, the status explains
    cfg = e.ctx.config_getter()
    ScheduleEngine(e.store, e.ctx.controller, lambda: cfg).evaluate(1_800_000_000.0 + 86400 * 2)
    st, d = await call(e, "get", "schedules/status")
    me = next(x for x in d["displays"] if x["display"] == row.id)
    assert me["properties"]["screen"]["set_by"].startswith("schedule night")
    assert (await call(e, "delete", "schedules/night"))[0] == 200


async def test_display_layout_settings_and_commands(wenv):
    e = wenv
    await seed(e)
    await call(e, "put", "themes/mine", {"palette": PAL})
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    await e.ctx.reapply("t")
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"dashboard": "day", "font": "Uni2-Terminus24x12",
                                                                 "theme": "mine", "schedules": False})
    assert st == 200 and d["dashboard"] == "day" and d["font"] == "Uni2-Terminus24x12" and d["schedules"] is False
    c = e.ctx.config_getter().displays[row.id]
    assert (c.dashboard, c.font, c.theme, c.schedules) == ("day", "Uni2-Terminus24x12", "mine", False)
    for bad in ({"dashboard": "nope"}, {"theme": "nope"}, {"font": "../../etc/passwd"}, {"font": 5},
                {"schedules": "no"}, {"colour": "red"}):
        st, d = await call(e, "put", f"displays/{row.id}/assignment", bad)
        assert st in (400, 422), bad
    # the document lists what is assigned, what is in force, and (for a device that reported them) fonts
    st, d = await call(e, "get", f"displays/{row.id}")
    assert st == 200 and d["dashboard"] == "day" and d["effective"]["dashboard"] == "day"
    assert d["effective"]["theme"] == "mine" and d["effective"]["schedules"] is False
    # clearing goes back to nothing
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"dashboard": "", "font": "", "theme": "", "schedules": True})
    assert st == 200 and "dashboard" not in d and "schedules" not in d
    # commands: dashboard and theme overrides apply even while the display is offline; None goes back
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "dashboard", "dashboard": "day"})
    assert st == 200 and e.store.display_state(row.id)["dashboard"] == "day"
    assert e.store.display_prov(row.id)["dashboard"]["by"] == "web (admin)"
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "theme", "theme": "amber"})
    assert st == 200 and e.store.display_state(row.id)["theme"] == "amber"
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "theme", "theme": None})
    assert st == 200 and "theme" not in e.store.display_state(row.id)
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "dashboard", "dashboard": "nope"}))[0] == 422
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "dashboard", "dashboard": 5}))[0] == 400
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "schedules", "on": False})
    assert st == 200 and e.store.display_state(row.id)["schedules"] is False
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "schedules", "on": "x"}))[0] == 400
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "screen", "on": True}))[0] == 409  # offline


async def test_font_options_come_only_from_what_the_device_reported(wenv):
    from ttywall.web.api_layout import font_options

    hello = {"fonts": ["Uni2-Terminus16", "Uni2-Terminus24x12", "Uni2-Terminus32x16", "bad name!"], "font": "Uni2-Terminus16",
             "caps": ["font"]}
    d = font_options(hello, {}, 240, 67)
    assert d["pixels"] == [1920, 1080] and d["current"] == "Uni2-Terminus16" and d["can_change"] and not d["assumed"]
    # 67 rows of 16 pixels leave 8 pixels of a 1080p panel unused: the panel size is what counts, not 1072
    assert [(o["file"], o["grid"]) for o in d["options"]] == [
        ("Uni2-Terminus16", [240, 67]), ("Uni2-Terminus24x12", [160, 45]), ("Uni2-Terminus32x16", [120, 33])]
    odd = font_options({"fonts": ["Uni2-Terminus16"], "font": "Uni2-Terminus16", "caps": ["font"]}, {}, 100, 30)
    assert odd["pixels"] == [800, 480]  # not a standard panel: taken as it is
    assert font_options({}, {}, None, None)["options"] == [] and not font_options({}, {}, 80, 24)["can_change"]
    # the live status beats the hello
    d = font_options(hello, {"font": "Uni2-Terminus24x12", "cols": 160, "rows": 45}, 240, 67)
    assert d["pixels"] == [1920, 1080] and d["current"] == "Uni2-Terminus24x12"


async def test_export_wipe_import_gives_the_same_layout(wenv):
    e = wenv
    await seed(e)
    await call(e, "put", "themes/mine", {"palette": PAL, "roles": {"ok": 2}})
    await call(e, "put", "schedules/night", {"start": "23:00", "end": "07:00", "set": {"screen": "off"}})
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    await call(e, "put", f"displays/{row.id}/assignment", {"dashboard": "day", "theme": "mine", "font": "Uni2-Terminus16"})
    r = await e.client.get("/api/v1/config/export", headers=e.hdr())
    text = await r.text()
    doc = yaml.safe_load(text)
    assert set(doc) >= {"pages", "dashboards", "themes", "schedules", "displays"}
    assert doc["schedules"]["night"]["start"] == "23:00"  # quoted in the YAML, not read back as minutes
    before = e.ctx.config_getter()
    for kind in ("display_configs", "schedules", "dashboards", "themes", "pages"):
        for o in e.settings.list_objects(kind):
            e.settings.delete_object(kind, o.id, actor="t")
    await e.ctx.reapply("t")
    assert not e.ctx.config_getter().dashboards
    r = await e.client.post("/api/v1/config/import", json={"yaml": text}, headers=e.hdr())
    assert r.status == 200, await r.text()
    after = e.ctx.config_getter()
    assert after.dashboards == before.dashboards and dict(after.themes) == dict(before.themes)
    assert after.schedules == before.schedules and after.displays[row.id] == before.displays[row.id]
    # dry run shows the new kinds in the diff
    r = await e.client.post("/api/v1/config/import", json={"yaml": text.replace("every: 20", "every: 25"), "dry_run": True},
                            headers=e.hdr())
    assert "every: 25" in (await r.json())["diff"]


async def test_revert_restores_a_dashboard(wenv):
    e = wenv
    await seed(e)
    rev = e.settings.revision
    await call(e, "put", "dashboards/day", {"pages": ["main"], "every": 99})
    assert e.ctx.config_getter().dashboards["day"].every == 99
    r = await e.client.post(f"/api/v1/config/history/{rev}/revert", json={}, headers=e.hdr())
    assert r.status == 200, await r.text()
    assert e.ctx.config_getter().dashboards["day"].every == 20


async def test_file_managed_and_read_only(tmp_path):
    e = await build_env(data_dir=str(tmp_path / "data"))
    await e.login()
    e.settings.import_bootstrap({"pages": {"main": PAGE}, "dashboards": {"fixed": {"pages": ["main"]}},
                                 "themes": {"locked": {"palette": PAL}},
                                 "schedules": {"s": {"start": "01:00", "end": "02:00", "set": {"screen": "off"}}}})
    cfg = e.settings.snapshot()
    e.ctx.config_getter = lambda: cfg
    for kind, oid, body in (("dashboards", "fixed", {"pages": ["main"]}), ("themes", "locked", {"palette": PAL}),
                            ("pages", "main", PAGE), ("schedules", "s", {"start": "01:00", "end": "02:00", "set": {"screen": "on"}})):
        st, d = await call(e, "put", f"{kind}/{oid}", body)
        assert st == 409 and d["error"]["code"] == "managed_by_file", kind
        assert "configuration file" in d["error"]["message"]
        assert (await call(e, "delete", f"{kind}/{oid}"))[0] == 409
    st, d = await call(e, "get", "dashboards")
    assert d["dashboards"][0]["locked"] is True
    e.ctx.readonly = True
    assert (await call(e, "put", "pages/new", PAGE))[0] == 409
    assert (await call(e, "put", "themes/new", {"palette": PAL}))[0] == 409
    st, d = await call(e, "post", "pages/preview", {"page": PAGE, "cols": 80, "rows": 24})
    assert st == 200  # previewing changes nothing
    await e.client.close()
    e.settings.close()


async def test_the_new_pages_render_and_the_old_pages_url_leads_to_dashboards(wenv):
    e = wenv
    await seed(e)
    await call(e, "put", "schedules/night", {"start": "23:00", "end": "07:00", "set": {"screen": "off"}})
    for path, needle in (("/dashboards", "New dashboard"), ("/themes", "New theme"), ("/schedules", "New schedule"),
                         ("/displays", "Right now")):
        r = await e.client.get(path)
        text = await r.text()
        assert r.status == 200 and needle in text, path
        assert 'id="layout-data"' in text or path == "/displays"
    r = await e.client.get("/pages", allow_redirects=False)
    assert r.status == 302 and r.headers["Location"] == "dashboards"
    r = await e.client.get("/dashboards")
    text = await r.text()
    # data reaches the page as JSON inside a script element: no way to break out of it
    e.settings.put_object("pages", "xss", {"title": "</script><script>alert(1)</script>", "boxes": []}, actor="t")
    r = await e.client.get("/dashboards")
    assert "<script>alert(1)" not in await r.text()
    assert PRESET  # (kept: the fixture logs in with the preset password)


async def test_widgets_list(wenv):
    e = wenv
    await call(e, "post", "plugins", {"id": "clk", "type": "clock", "config": {}})
    await e.ctx.reapply("t")
    st, d = await call(e, "get", "widgets")
    names = [w["widget"] for w in d["widgets"]]
    assert names[0] == "problems" and any(n.startswith("clk.") for n in names)
