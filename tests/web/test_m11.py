"""M11 acceptance, web side: dashboards, the page editor with server-rendered previews, themes, schedules,
display layout settings, YAML round trip, file-managed objects and read-only mode."""

from __future__ import annotations

import json

import pytest
import yaml

from tests.web.conftest import PRESET, build_env
from ttywall.app import apply_config
from ttywall.core import pagelayout as PL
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
                               ("get", "schedules/status", None)):
        r = await getattr(c2, method)("/api/v1/" + path, json=body, headers=h) if body is not None \
            else await getattr(c2, method)("/api/v1/" + path, headers=h)
        assert r.status == 403, path
    # the widget list holds names and sizes only: read scope (docs/ai-agents.md)
    assert (await c2.get("/api/v1/widgets")).status == 200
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


async def test_page_layout_is_validated_and_the_server_places_boxes(wenv):
    e = wenv
    two = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 8, 12]}]}
    # overlapping boxes are refused on save, with the reason; touching boxes are fine
    over = {**two, "boxes": two["boxes"] + [{"widget": "problems", "at": [7, 0, 5, 12]}]}
    st, d = await call(e, "put", "pages/over", over)
    assert st == 422 and "overlaps" in d["error"]["message"] and e.settings.get_object("pages", "over") is None
    over["boxes"][1]["at"] = [8, 0, 4, 12]
    assert (await call(e, "put", "pages/over", over))[0] == 201
    # a preview still draws an overlapping page and lists what is wrong
    over["boxes"][1]["at"] = [7, 0, 5, 12]
    st, d = await call(e, "post", "pages/preview", {"page": over, "cols": 80, "rows": 24})
    assert st == 200 and d["area"] == [0, 1, 80, 22] and "overlaps" in d["layout_problems"][0]
    # add: the first free space; a full page has none
    st, d = await call(e, "post", "pages/layout", {"op": "add", "page": two, "widget": "x.clock"})
    assert st == 200 and d["box"]["widget"] == "x.clock" and d["box"]["at"][:2] == [8, 0]
    full = {**two, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}
    st, d = await call(e, "post", "pages/layout", {"op": "add", "page": full, "widget": "x.clock"})
    assert st == 422 and "no free space" in d["error"]["message"]
    # arrange: one new position per box, in order, filling the grid
    st, d = await call(e, "post", "pages/layout", {"op": "arrange", "page": over})
    assert st == 200 and len(d["at"]) == 2 and sum(w * h for _, _, w, h in d["at"]) == 144
    assert (await call(e, "post", "pages/layout", {"op": "nope", "page": over}))[0] == 400
    assert (await call(e, "post", "pages/layout", {"op": "add", "page": over, "widget": 5}))[0] == 422
    assert (await call(e, "post", "pages/layout", {"op": "arrange", "page": {"grid": {"cols": 0, "rows": 1}}}))[0] == 422
    # fill: the boxes grow into free cells next to them (the gap a removed box left), never overlapping
    gap = {**two, "boxes": [{"widget": "problems", "at": [0, 0, 6, 12]}, {"widget": "x.clock", "at": [9, 0, 3, 12]}]}
    st, d = await call(e, "post", "pages/layout", {"op": "fill", "page": gap})
    assert st == 200 and d["at"][0][0] == 0 and d["at"][1][0] + d["at"][1][2] == 12
    assert d["at"][0][2] + d["at"][1][2] == 12
    # move: the dragged box stays, the box in its way is pushed, the server and the browser agree on the result
    stack = {**two, "boxes": [{"widget": "problems", "at": [0, 0, 12, 4]}, {"widget": "x.clock", "at": [0, 4, 12, 4]}]}
    st, d = await call(e, "post", "pages/layout", {"op": "move", "page": stack, "index": 0, "at": [0, 2, 12, 4],
                                                    "gravity": False})
    assert st == 200 and d["at"] == [[0, 2, 12, 4], [0, 6, 12, 4]]
    st, d = await call(e, "post", "pages/layout", {"op": "move", "page": stack, "index": 0, "at": [0, 6, 12, 6]})
    assert st == 200 and d["at"][1][1] < 6  # the other box makes room by going up instead (and gravity floats both)
    full = {**two, "boxes": [{"widget": "problems", "at": [0, 0, 12, 6]}, {"widget": "x.clock", "at": [0, 6, 12, 6]}]}
    st, d = await call(e, "post", "pages/layout", {"op": "move", "page": full, "index": 0, "at": [0, 0, 12, 7], "edge": "s"})
    assert st in (200, 422)  # the neighbour gives up a row, or is at its minimum
    st, d = await call(e, "post", "pages/layout", {"op": "move", "page": full, "index": 0, "at": [0, 2, 12, 7]})
    assert st == 422 and "no room" in d["error"]["message"]
    assert (await call(e, "post", "pages/layout", {"op": "move", "page": full, "index": 0, "at": [0, 0, 12, 7], "edge": "x"}))[0] == 422
    assert (await call(e, "post", "pages/layout", {"op": "move", "page": stack, "index": 9, "at": [0, 0, 1, 1]}))[0] == 422
    assert (await call(e, "post", "pages/layout", {"op": "move", "page": stack, "index": 0, "at": "x"}))[0] == 422
    # arrange sizes: natural and fill report what is left; fit gives one box its preferred size
    st, d = await call(e, "post", "pages/layout", {"op": "arrange", "page": stack, "sizes": "natural", "cols": 240, "rows": 67})
    assert st == 200 and len(d["at"]) == 2 and d["leftover"] == 144 - sum(w * h for _, _, w, h in d["at"])
    st, d2 = await call(e, "post", "pages/layout", {"op": "arrange", "page": stack, "sizes": "fill"})
    assert st == 200 and d2["leftover"] <= d["leftover"]
    assert (await call(e, "post", "pages/layout", {"op": "arrange", "page": stack, "sizes": "huge"}))[0] == 422
    st, d = await call(e, "post", "pages/layout", {"op": "fit", "page": stack, "index": 1, "cols": 160, "rows": 45})
    assert st == 200 and len(d["at"]) == 2
    many = {**two, "boxes": [{"widget": "x.clock", "at": [0, 0, 1, 1]}] * (PL.MAX_BOXES + 1)}
    assert (await call(e, "post", "pages/layout", {"op": "arrange", "page": many}))[0] == 422
    # an import through the web interface follows the same rules
    r = await e.client.post("/api/v1/config/import", json={"yaml": yaml.safe_dump({"pages": {"imp": over}})}, headers=e.hdr())
    assert r.status == 422 and "overlaps" in (await r.json())["error"]["message"]
    assert e.settings.get_object("pages", "imp") is None
    # the widget list carries the sizes the editor works with
    st, d = await call(e, "get", "widgets")
    assert st == 200 and d["widgets"][0]["min"] and d["widgets"][0]["default"]


async def test_themes_builtin_custom_preview_and_validation(wenv):
    e = wenv
    await seed(e)
    st, d = await call(e, "get", "themes")
    ids = [t["id"] for t in d["themes"]]
    assert ids[:8] == ["dark16", "light16", "high-contrast", "amber", "green", "red", "colour-blind", "console"]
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
    assert set(me["properties"]) == {"screen", "dashboard", "page", "theme", "rotate", "flash", "screensaver",
                                     "night", "brightness"} and me["schedules_on"]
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
    # a page the display would ignore (not in its dashboard) is refused instead of answered ok
    from types import SimpleNamespace
    e.ctx.registry.add(row.id)  # connected
    real_connected = e.ctx.hub.connected
    e.ctx.hub.connected = lambda d: True
    e.ctx.registry.pages_for = lambda d: ["main"]
    e.ctx.registry.dashboard_for = lambda d: SimpleNamespace(id="day")
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "page", "page": "net"})
    assert st == 409 and 'dashboard "day"' in str(d)
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "page", "page": "main"}))[0] == 200
    del e.ctx.registry.pages_for, e.ctx.registry.dashboard_for
    del e.ctx.registry.v[row.id]
    e.ctx.hub.connected = real_connected
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "dashboard", "dashboard": 5}))[0] == 400
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "schedules", "on": False})
    assert st == 200 and e.store.display_state(row.id)["schedules"] is False
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "schedules", "on": "x"}))[0] == 400
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "screen", "on": True}))[0] == 409  # offline
    # a font trial needs a connected display
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "font_test", "font": "Uni2-Terminus16"}))[0] == 409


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


async def test_the_pages_page_renders_and_the_old_urls_lead_to_it(wenv):
    e = wenv
    await seed(e)
    await call(e, "put", "schedules/night", {"start": "23:00", "end": "07:00", "set": {"screen": "off"}})
    for path, needle in (("/pages", "New dashboard"), ("/pages", "New page"), ("/themes", "New theme"), ("/schedules", "New schedule"),
                         ("/displays", "static/control.js")):
        r = await e.client.get(path)
        text = await r.text()
        assert r.status == 200 and needle in text, path
        assert 'id="layout-data"' in text or path == "/displays"
    assert 'id="page-new"' not in await (await e.client.get("/displays")).text()
    for old, new in (("/displays?page=main&box=1", "pages?page=main&box=1"),
                     ("/displays?page=a%26b", "pages?page=a%26b"), ("/dashboards", "pages#dashboards")):
        r = await e.client.get(old, allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == new
    r = await e.client.get("/pages")
    text = await r.text()
    # data reaches the page as JSON inside a script element: no way to break out of it
    e.settings.put_object("pages", "xss", {"title": "</script><script>alert(1)</script>", "boxes": []}, actor="t")
    for path in ("/pages", "/displays"):
        assert "<script>alert(1)" not in await (await e.client.get(path)).text()
    assert PRESET  # (kept: the fixture logs in with the preset password)


async def test_widgets_list(wenv):
    e = wenv
    await call(e, "post", "plugins", {"id": "clk", "type": "clock", "config": {}})
    await e.ctx.reapply("t")
    st, d = await call(e, "get", "widgets")
    names = [w["widget"] for w in d["widgets"]]
    assert names[0] == "problems" and any(n.startswith("clk.") for n in names)
    assert "self.collectors" in names  # #445: the built-in self source is offered without adding it


async def test_view_api_is_open_to_viewers_and_rotates_like_a_dashboard(wenv):
    e = wenv
    await seed(e)
    await call(e, "put", "dashboards/two", {"pages": ["main", "main"], "every": 5})
    st, d = await call(e, "get", "view?dashboard=two&index=1&cols=120&rows=33")
    assert st == 200 and d["index"] == 1 and d["pages"] == ["main", "main"] and d["dwell"] == [5.0, 5.0]
    assert len(d["lines"]) == 33 and d["dashboard"] == "two"
    text = ["".join(r[0] for r in line) for line in d["lines"]]
    # the header names the page (not the editor's "PREVIEW"), the status line does not pretend to be a display
    assert "page 2/2 MAIN" in text[0] and "PREVIEW" not in text[0], text[0]
    assert "display browser (120x33)" in text[-1], text[-1]
    assert (await call(e, "get", "view?dashboard=two&index=-1&cols=80&rows=24"))[1]["index"] == 1
    assert (await call(e, "get", "view?page=main&cols=x"))[0] == 400
    # Displays > Open: follows the display itself, live; /view keeps a well-formed size and drops anything else
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    await e.ctx.reapply("t")
    await call(e, "put", f"displays/{row.id}/assignment", {"dashboard": "two"})
    html = await (await e.client.get("/displays")).text()
    assert f'href="view?display={row.id}"' in html and 'target="_blank"' in html
    html = await (await e.client.get(f"/view?display={row.id}")).text()
    assert f'data-display="{row.id}"' in html
    assert (await e.client.get("/view?display=nope")).status == 404
    html = await (await e.client.get("/view?dashboard=two&size=160x45")).text()
    assert 'data-size="160x45"' in html
    html = await (await e.client.get('/view?dashboard=two&size=1"><script>')).text()
    assert 'data-size=""' in html and "<script>" not in html.split("</head>")[1]
    assert (await call(e, "get", "view?page=main&cols=80&rows=24"))[0] == 200
    assert (await call(e, "get", "view?dashboard=zzz"))[0] == 404
    assert (await call(e, "get", "view"))[0] == 400
    assert (await call(e, "get", "view?page=main&cols=5&rows=5"))[0] == 422
    e.add_user("vera", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer

    c2 = TestClient(TestServer(e.app))
    await c2.start_server()
    await e.login("vera", "viewer-password-1", c2)
    assert (await c2.get("/api/v1/view?page=main")).status == 200
    assert (await c2.get("/view?page=main")).status == 200
    await c2.close()


def test_widget_size_hints_from_plugins_are_checked():
    """A widget's ``size_hints`` is only used when it is SizeHints-shaped; anything else falls back to the table."""
    from types import SimpleNamespace as NS

    from ttywall.plugin_api import SizeHints
    from ttywall.web.api_layout import _hints_of

    class Good:
        size_hints = SizeHints((10, 2), (40, 6), (80, 12), "width")

    assert _hints_of(Good) == PL.Spec((10, 2), (40, 6), (80, 12), "width")
    assert _hints_of(object) is None
    for bad in (NS(min=5, preferred=(4, 4)), NS(min=(1, 1), preferred=("a", 2)), NS(min=(1, 1), preferred=(2, 2), max=(0, 3)),
                NS(min=(1, 1), preferred=(2, 2), grow="sideways"), NS(min=(1, 1, 1), preferred=(2, 2)),
                NS(min=(True, 1), preferred=(2, 2)), "nonsense"):
        assert _hints_of(type("W", (), {"size_hints": bad})) is None, bad


async def test_renaming_a_page_updates_every_reference(wenv):
    e = wenv
    await seed(e)  # dashboard "day" uses pages main and net (dwell for net)
    st, d = await call(e, "post", "pages/net/rename", {"to": "network"})
    assert st == 200 and d["id"] == "network" and "dashboards/day" in d["updated"]
    cfg = e.ctx.config_getter()
    assert "net" not in cfg.pages and "network" in cfg.pages
    assert cfg.dashboards["day"].pages == ("main", "network") and cfg.dashboards["day"].dwell == {"network": 40}
    # refused: an existing name, a bad name, an unknown page; nothing changes
    assert (await call(e, "post", "pages/network/rename", {"to": "main"}))[0] == 409
    assert (await call(e, "post", "pages/network/rename", {"to": "bad name"}))[0] == 422
    assert (await call(e, "post", "pages/nope/rename", {"to": "x"}))[0] == 404
    assert "network" in e.ctx.config_getter().pages


async def test_display_mode_fps_bandwidth_settings_and_command(wenv):
    """D26: the Display settings carry the mode (text by default), fps and the bandwidth cap; the document says what
    the client can draw; a command overrides the mode."""
    e = wenv
    await seed(e)
    row, _ = e.ctx.displays.create("wall-g", actor="t")
    await e.ctx.reapply("t")
    st, d = await call(e, "get", f"displays/{row.id}")
    assert d["mode"] == "text" and d["effective"]["mode"] == "text" and d["fps"] == 15 and d["bandwidth"] == 500.0
    assert d["graphics"]["capable"] is False and d["graphics"]["active"] is False
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"mode": "graphics", "fps": 10, "bandwidth": 300})
    assert st == 200 and (d["mode"], d["fps"], d["bandwidth"]) == ("graphics", 10, 300)
    c = e.ctx.config_getter().displays[row.id]
    assert (c.mode, c.fps, c.bandwidth) == ("graphics", 10, 300.0)
    for bad in ({"mode": "3d"}, {"fps": 2}, {"fps": 40}, {"bandwidth": 5}, {"fps": True}, {"bandwidth": "x"}):
        assert (await call(e, "put", f"displays/{row.id}/assignment", bad))[0] in (400, 422), bad
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell": "repeat"})   # #135
    assert st == 200 and d["bell"] == "repeat" and e.ctx.config_getter().displays[row.id].bell == "repeat"
    assert (await call(e, "get", f"displays/{row.id}"))[1]["bell"] == "repeat"
    assert (await call(e, "put", f"displays/{row.id}/assignment", {"bell": "loud"}))[0] in (400, 422)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell": "off"})
    assert st == 200 and "bell" not in d
    q = {"from": "22:00", "to": "07:00", "mode": "once"}   # #256 quiet hours
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell_quiet": q})
    assert st == 200 and e.ctx.config_getter().displays[row.id].bell_quiet == (1320, 420, "once")
    assert (await call(e, "get", f"displays/{row.id}"))[1]["bell_quiet"] == q
    for bad in ({"from": "25:00", "to": "07:00"}, {"from": "22:00"}, {"from": "22:00", "to": "07:00", "mode": "loud"},
                {"from": "22:00", "to": "07:00", "x": 1}, "22:00"):
        r = await call(e, "put", f"displays/{row.id}/assignment", {"bell_quiet": bad})
        assert r[0] in (400, 422) and r[1]["error"].get("field", "").startswith("bell_quiet"), (bad, r)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell_pattern": {"count": 1, "every": 30}})   # #543
    assert st == 200 and d["bell_pattern"] == {"count": 1, "every": 30}
    assert e.ctx.config_getter().displays[row.id].bell_pattern == (1, 30, 10)
    assert (await call(e, "get", f"displays/{row.id}"))[1]["bell_pattern"] == {"count": 1, "every": 30, "max": 10}
    for bad in ({"count": 6}, {"every": 5}, {"max": 0}, {"loud": 1}, {"count": 2.5}, [1, 2], "x"):
        r = await call(e, "put", f"displays/{row.id}/assignment", {"bell_pattern": bad})
        assert r[0] == 422 and r[1]["error"].get("field") == "bell_pattern", (bad, r)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell_pattern": None})
    assert st == 200 and "bell_pattern" not in d and e.ctx.config_getter().displays[row.id].bell_pattern == (3, 60, 10)
    e.store.set_display_state(row.id, bell_quiet_from="23:00", bell_quiet_mode="off")   # MQTT overrides (#442)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"theme": ""})   # without bell_quiet: kept
    assert e.store.display_state(row.id)["bell_quiet_from"] == "23:00"
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"bell_quiet": {"from": "", "to": "", "mode": "off"}})
    assert not {"bell_quiet_from", "bell_quiet_mode"} & set(e.store.display_state(row.id))   # the saved setting counts
    assert st == 200 and "bell_quiet" not in d and e.ctx.config_getter().displays[row.id].bell_quiet is None
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"lock_vt": True})   # #272
    assert st == 200 and d["lock_vt"] is True and e.ctx.config_getter().displays[row.id].lock_vt is True
    g = (await call(e, "get", f"displays/{row.id}"))[1]
    assert g["lock_vt"] is True and g["effective"]["lock_vt"] is True
    assert g["console_lock"] == {"supported": False, "owned": False, "locked": None, "local": False, "connected": False}
    e.store.set_display_state(row.id, lock_vt=False)   # an MQTT switch: kept when a request is refused
    assert (await call(e, "put", f"displays/{row.id}/assignment", {"lock_vt": "maybe"}))[0] in (400, 422)
    assert e.store.display_state(row.id)["lock_vt"] is False
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"theme": ""})   # without lock_vt: kept too
    assert st == 200 and e.store.display_state(row.id)["lock_vt"] is False
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"lock_vt": False})
    assert st == 200 and "lock_vt" not in d and e.ctx.config_getter().displays[row.id].lock_vt is False
    assert "lock_vt" not in e.store.display_state(row.id)   # the saved setting replaces the MQTT switch
    assert (await call(e, "get", f"displays/{row.id}"))[1]["jitter"] is False   # #85: off by default
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"jitter": True})
    assert st == 200 and d["jitter"] is True and e.ctx.config_getter().displays[row.id].jitter is True
    assert (await call(e, "get", f"displays/{row.id}"))[1]["jitter"] is True
    assert (await call(e, "put", f"displays/{row.id}/assignment", {"jitter": "maybe"}))[0] in (400, 422)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"jitter": False})
    assert st == 200 and "jitter" not in d and e.ctx.config_getter().displays[row.id].jitter is False
    assert (await call(e, "get", f"displays/{row.id}"))[1]["games"] == "off"   # #604: off by default
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"games": "on"})
    assert st == 200 and d["games"] == "on" and e.ctx.config_getter().displays[row.id].games is True
    assert (await call(e, "get", f"displays/{row.id}"))[1]["games"] == "on"
    assert (await call(e, "put", f"displays/{row.id}/assignment", {"games": "maybe"}))[0] in (400, 422)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"games": "off"})
    assert st == 200 and "games" not in d and e.ctx.config_getter().displays[row.id].games is False
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "mode", "mode": "text"})
    assert st == 200 and e.store.display_state(row.id)["mode"] == "text"
    st, d = await call(e, "get", f"displays/{row.id}")
    assert d["mode"] == "graphics" and d["effective"]["mode"] == "text"
    assert (await call(e, "post", f"displays/{row.id}/command", {"command": "mode", "mode": "x"}))[0] == 400
    st, d = await call(e, "post", f"displays/{row.id}/command", {"command": "mode", "mode": None})
    assert st == 200 and "mode" not in e.store.display_state(row.id)
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"mode": "text", "fps": None, "bandwidth": None})
    assert st == 200 and "mode" not in d and "fps" not in d


async def test_a_wrong_widget_option_is_refused_naming_page_box_option_and_allowed_values(wenv):
    e = wenv
    e.settings.put_object("plugins", "sky", {"id": "sky", "type": "adsb", "url": "http://192.0.2.5:8080"})
    bad = {"grid": {"cols": 2, "rows": 1}, "boxes": [{"widget": "problems", "at": [0, 0, 1, 1]},
                                                       {"widget": "sky.radar", "at": [1, 0, 1, 1],
                                                        "options": {"list": False}}]}
    st, d = await call(e, "put", "pages/radar", bad)
    assert st == 422
    msg = d["error"]["message"]
    for word in ("radar", "box 2", "sky.radar", "list", "auto, right, off"):
        assert word in msg, (word, msg)
    assert e.settings.get_object("pages", "radar") is None  # nothing written
    bad["boxes"][1]["options"] = {"list": "off"}
    assert (await call(e, "put", "pages/radar", bad))[0] == 201


def test_content_sizes_asks_the_widget_with_the_live_view():
    """Issue #280: boxes whose widget defines preferred_size get its answer; others and failures are left out."""
    from types import SimpleNamespace

    from ttywall.web.api_layout import content_sizes

    class Sized:
        def __init__(self, o):
            self.n = o.get("n", 1)

        def preferred_size(self, view, cols):
            return 30 + self.n, view.source_id == "s" and cols

    class Bad:
        def __init__(self, o):
            pass

        def preferred_size(self, view, cols):
            raise RuntimeError("x")

    store = SimpleNamespace(source_ids=lambda: ["s"], view=lambda p: SimpleNamespace(source_id=p),
                            widget_factories=lambda p: {"sized": Sized, "bad": Bad, "plain": dict})
    doc = {"boxes": [{"widget": "s.sized", "options": {"n": 4}}, {"widget": "s.bad"}, {"widget": "s.plain"},
                     {"widget": "problems"}, {"widget": "gone.sized"}]}
    assert content_sizes(SimpleNamespace(store=store), doc, (200, 40)) == {0: (34, 200)}


async def test_night_and_brightness_commands_and_assignment(wenv):
    """#799: the display command and the assignment take the settings, refuse bad ones and leave an audit entry."""
    e = wenv
    await seed(e)
    row, _ = e.ctx.displays.create("wall-a", actor="t")
    await e.ctx.reapply("t")
    cmd = f"displays/{row.id}/command"
    assert (await call(e, "post", cmd, {"command": "night", "night": "red"}))[0] == 200
    assert (await call(e, "post", cmd, {"command": "brightness", "brightness": 40}))[0] == 200
    assert (e.store.display_state(row.id)["night"], e.store.display_state(row.id)["brightness"]) == ("red", 40)
    st, d = await call(e, "get", f"displays/{row.id}")
    assert (d["night"], d["brightness"]) == ("off", 100) and (d["effective"]["night"], d["effective"]["brightness"]) == ("red", 40)
    for bad in ({"command": "night", "night": "blue"}, {"command": "brightness", "brightness": 5},
                {"command": "brightness", "brightness": "40"}, {"command": "brightness", "brightness": True}):
        assert (await call(e, "post", cmd, bad))[0] == 400, bad
    st, d = await call(e, "get", "audit")
    assert any("night" in json.dumps(x) for x in d["audit"]), d
    # saving the setting wins over the earlier command
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"night": "off", "brightness": 80})
    assert st == 200, d
    assert "night" not in e.store.display_state(row.id) or e.store.display_state(row.id)["night"] is None
    assert e.ctx.config_getter().displays[row.id].brightness == 80
    assert (await call(e, "put", f"displays/{row.id}/assignment", {"brightness": 5}))[0] == 422
