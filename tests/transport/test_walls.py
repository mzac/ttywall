"""Video walls (#134): one page across several displays."""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import FakeClock
from ttywall.config import ConfigError, build_config
from ttywall.control.controller import StoreController
from ttywall.core import walls as W
from ttywall.core.state import Snapshot, Store
from ttywall.render.cells import Grid
from ttywall.render.term import XTERM
from ttywall.transport.viewers import Viewer, ViewerRegistry

BASE = {
    "plugins": [{"id": "nas", "type": "clock"}],
    "pages": {"p1": {"boxes": [{"widget": "problems", "title": "WALLBOX", "at": [0, 0, 12, 12]}]},
              "p2": {"boxes": [{"widget": "problems", "title": "SECOND", "at": [0, 0, 12, 12]}]}},
    "displays": {"d1": {"pages": ["p1", "p2"]}, "d2": {}, "d3": {}, "d4": {}, "solo": {}},
}


def cfg(**walls):
    return build_config({**BASE, "walls": walls})


def test_slices_and_bezel_geometry():
    w = W.Wall("w", (("a", "b"), ("c", "d")), bezel_cols=2, bezel_rows=1)
    lay = W.layout(w, {"a": (40, 10), "b": (30, 10), "c": (40, 12), "d": (40, 12)})
    assert (lay.cols, lay.rows) == (40 + 2 + 40, 10 + 1 + 12)  # widest member per column, tallest per row
    assert lay.origin == {"a": (0, 0), "b": (42, 0), "c": (0, 11), "d": (42, 11)}
    assert W.layout(w, {}) is None
    full = Grid(10, 4)
    for y in range(4):
        full.set_run(0, y, "0123456789", 7, 0, False)
    g = W.slice_grid(full, 7, 1, 5, 2)  # reaches past the edge: blank there
    assert g.row_text(0) == "789  " and g.row_text(1) == "789  "


def test_config_checks():
    assert cfg(w={"grid": [["d1", "d2"]]})  # accepted
    with pytest.raises(ConfigError, match="unknown display"):
        cfg(w={"grid": [["d1", "nope"]]})
    with pytest.raises(ConfigError, match="same number"):
        cfg(w={"grid": [["d1", "d2"], ["d3"]]})
    with pytest.raises(ConfigError, match="also in wall"):
        cfg(a={"grid": [["d1", "d2"]]}, b={"grid": [["d2", "d3"]]})
    with pytest.raises(ConfigError, match="twice"):
        cfg(a={"grid": [["d1", "d1"]]})
    with pytest.raises(ConfigError, match="unknown page"):
        cfg(a={"grid": [["d1"]], "page": "zzz"})
    assert cfg().walls == {}  # default off


class Rig:
    def __init__(self, config, ids, size=(40, 12)):
        self.clock = FakeClock(1_800_000_000.0)
        self.store = Store(clock=self.clock)
        self.config = config
        self.store.pages = config.pages
        self.reg = ViewerRegistry(self.store, config, clock=self.clock, attach=lambda p: b"A")
        self.out: dict[str, list[bytes]] = {}
        self.v: dict[str, Viewer] = {}
        for i in ids:
            self.join(i, size)
        self.pass_()

    def join(self, i, size=(40, 12)):
        self.out[i] = []
        self.v[i] = Viewer(i, size[0], size[1], XTERM, "", self.out[i].append)
        self.reg.add(self.v[i])

    def pass_(self, dt=0.2):
        self.clock.advance(dt)
        self.reg.render_pass()

    def text(self, i):
        g = self.v[i].last_grid
        return [g.row_text(y) for y in range(g.rows)]


def test_page_spans_two_displays_and_matches_one_big_render():
    r = Rig(cfg(w={"grid": [["d1", "d2"]], "bezel": {"cols": 2}}), ["d1", "d2"])
    a, b = r.text("d1"), r.text("d2")
    assert "WALLBOX" in a[1] and "WALLBOX" not in b[1]
    solo_cfg = cfg()
    s = Rig(solo_cfg, ["solo"], size=(82, 12))
    big = s.text("solo")
    for y in range(1, 11):  # not the header and footer: they name the display
        assert a[y] == big[y][:40]
        assert b[y] == big[y][42:82]


def test_follows_the_lead_page_and_a_fixed_page():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.reg.command_page("d1", "p2")
    r.pass_()
    assert "SECOND" in r.text("d1")[1]
    r2 = Rig(cfg(w={"grid": [["d1", "d2"]], "page": "p2"}), ["d1", "d2"])
    assert "SECOND" in r2.text("d1")[1]


def test_member_missing_keeps_the_others_and_a_two_by_two_wall():
    r = Rig(cfg(w={"grid": [["d1", "d2"], ["d3", "d4"]]}), ["d1", "d2", "d3"])
    assert "WALLBOX" in r.text("d1")[1]
    r.reg.remove(r.v["d2"])
    r.pass_()
    assert "WALLBOX" in r.text("d1")[1] and r.text("d3")


def test_display_outside_a_wall_and_disabled_wall_are_unchanged():
    r = Rig(cfg(w={"grid": [["d1", "d2"]], "enabled": False}), ["d1", "d2"])
    assert "WALLBOX" in r.text("d2")[1]  # its own page, no slicing
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2", "solo"])
    assert "WALLBOX" in r.text("solo")[1]


def test_only_changes_are_sent():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    n = len(r.out["d2"])
    r.pass_(0.2)
    assert len(r.out["d2"]) == n


def test_without_the_lead_the_first_connected_member_drives_the_whole_wall():
    r = Rig(cfg(w={"grid": [["d1", "d2", "d3"]]}), ["d2", "d3"])
    r.v["d2"].page, r.v["d3"].page = "p2", "p1"
    r.reg.command_page("d2", "p2")
    r.pass_()
    assert r.v["d2"].last_key[2] == r.v["d3"].last_key[2] == "p2"  # the same page on every member, not each one's own


def test_a_message_for_one_member_keeps_the_boxes_lined_up():
    """A message for any member shows once on the whole wall, so every member slices the same render (a banner on one
    member's render alone would shift its rows against its neighbours)."""
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.store.messages.post("hello wall", target={"display": "d2"})
    r.pass_(1.0)
    assert r.v["d1"].last_key[:-2] == r.v["d2"].last_key[:-2]
    a, b = r.text("d1"), r.text("d2")
    assert any("hello wall" in row for row in a + b)
    top = next(y for y in range(12) if "WALLBOX" in a[y])
    assert "WALLBOX" not in b[top]
    assert b[top].strip()[:1] in ("─", "-", "+", "┐", "═", "╗", "┌")  # the same box border row on the right half


def test_wall_ids_and_page_rename(tmp_path):
    from ttywall.config import validate_dict

    with pytest.raises(ConfigError):
        validate_dict({"walls": {"lobby_file": {"grid": [["d1"]]}}})  # would read as a secret reference
    from ttywall.settings.process import ProcessSettings
    from ttywall.settings.store import SettingsStore

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    for pid, doc in BASE["pages"].items():
        st.put_object("pages", pid, doc, actor="t")
    for did in ("d1", "d2"):
        st.put_object("display_configs", did, {}, actor="t")
    st.set_section("walls", {"w": {"grid": [["d1", "d2"]], "page": "p2"}}, actor="t")
    with pytest.raises(ConfigError):
        st.delete_object("display_configs", "d2", actor="t")  # still in the wall
    assert "walls/w" in st.rename_page("p2", "second", actor="t")
    assert st.get_section("walls")[0]["w"]["page"] == "second"
    from types import SimpleNamespace
    from ttywall.web.api_layout import page_usage

    assert page_usage(SimpleNamespace(settings=st))["second"] == [{"kind": "wall", "id": "w", "detail": "wall w"}]


def test_identify_of_one_member_shows_its_id_and_the_others_keep_the_page():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    before = r.text("d1")
    assert r.reg.command_identify("d2")
    r.pass_()
    ident = "\n".join(r.text("d2"))
    assert "WALLBOX" not in ident and ident != "\n".join(r.text("d1"))
    assert r.text("d1") == before  # the other member is not touched
    r.pass_(6.0)  # the identify time runs out: the slice of the wall is back
    assert "WALLBOX" in "\n".join(r.text("d1")) and "\n".join(r.text("d2")) != ident


def test_dismissing_the_banner_on_any_member_puts_it_away_on_the_whole_wall():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.store.messages.post("hello wall")
    r.pass_(1.0)
    assert r.v["d2"].msg_banner and r.v["d1"].msg_banner  # every member can dismiss it
    r.reg.dismiss_message(r.v["d2"], r.v["d2"].msg_banner[5])
    r.pass_(1.0)
    assert not any("hello wall" in row for row in r.text("d1") + r.text("d2"))
    assert r.v["d1"].last_key[:-2] == r.v["d2"].last_key[:-2]  # still one render, no shifted rows


def test_members_of_mixed_sizes_and_profiles_each_get_their_slice():
    from ttywall.render.term import LINUX

    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), [])
    r.out["d1"], r.out["d2"] = [], []
    r.v["d1"] = Viewer("d1", 30, 10, XTERM, "", r.out["d1"].append)
    r.v["d2"] = Viewer("d2", 50, 14, LINUX, "", r.out["d2"].append)
    for i in ("d1", "d2"):
        r.reg.add(r.v[i])
    r.pass_()
    lay = r.reg.wall_layout(r.config.walls["w"])
    assert (lay.cols, lay.rows) == (80, 14)
    assert (r.v["d1"].last_grid.cols, r.v["d1"].last_grid.rows) == (30, 10)
    assert (r.v["d2"].last_grid.cols, r.v["d2"].last_grid.rows) == (50, 14)
    assert "WALLBOX" in "\n".join(r.text("d1"))


def test_a_dismissed_banner_stays_away_when_the_lead_reconnects():
    r = Rig(cfg(w={"grid": [["d1", "d2"]]}), ["d1", "d2"])
    r.store.messages.post("hello wall")
    r.pass_(1.0)
    r.reg.dismiss_message(r.v["d2"], r.v["d2"].msg_banner[5])
    r.pass_(1.0)
    r.reg.remove(r.v["d1"])
    r.pass_(1.0)
    r.join("d1")  # a fresh session of the lead: nothing dismissed on it yet
    r.pass_(1.0)
    assert not any("hello wall" in row for row in r.text("d1") + r.text("d2"))
    r.store.messages.post("second note")
    r.pass_(1.0)
    assert any("second note" in row for row in r.text("d1") + r.text("d2"))  # a new message still shows


def test_the_leads_kpi_strip_spans_the_wall():
    """#11: the lead's dashboard strip is one row across the combined width, and follows its source."""
    from ttywall.core.state import Snapshot

    c = build_config({**BASE, "walls": {"w": {"grid": [["d1", "d2"]]}},
                      "dashboards": {"main": {"pages": ["p1"], "kpi": [
                          {"source": "nas", "fact": "a", "label": "first"},
                          {"source": "nas", "fact": "b", "label": "second"}]}},
                      "displays": {"d1": {"dashboard": "main"}, "d2": {}}})
    r = Rig(c, [], size=(40, 12))
    r.store.publish("nas", Snapshot(items=[], facts={"a": 11, "b": 22}))
    r.join("d1")
    r.join("d2")
    r.pass_()
    a, b = r.text("d1"), r.text("d2")
    assert "FIRST" in a[1] and "11" in a[1] and "SECOND" in b[1] and "22" in b[1], (a[1], b[1])
    assert "WALLBOX" in a[2]  # the page moved down one row
    r.store.publish("nas", Snapshot(items=[], facts={"a": 11, "b": 99}))
    r.pass_()
    assert "99" in r.text("d2")[1]


# ---- rotation and keyboard per wall ---------------------------------------------------------------------------------

def rot_cfg(**wall):
    base = {**BASE, "displays": {"d1": {"pages": ["p1", "p2"], "rotate": "10s", "keyboard": {"mode": "navigate"}},
                                 "d2": {"rotate": "3s", "keyboard": {"mode": "off"}}}}
    return build_config({**base, "walls": {"w": {"grid": [["d1", "d2"]], **wall}}})


class KeyRig(Rig):
    def join(self, i, size=(40, 12)):
        self.out[i], self.sent = [], getattr(self, "sent", {})
        self.sent[i] = []
        self.v[i] = Viewer(i, size[0], size[1], XTERM, "", self.out[i].append, self.sent[i].append, caps=("keys",),
                           framed=True)
        self.reg.add(self.v[i])

    def key(self, display, name):
        assert self.reg.keyboard.on_key(self.v[display], name) == "accepted"
        self.pass_()


def test_the_wall_rotates_as_one_with_the_leads_setting():
    r = KeyRig(rot_cfg(), ["d2", "d1"])  # the lead attaches last and takes over what the wall shows
    r.pass_(4.0)  # d2's own 3 s does not count inside the wall
    assert {v.page for v in r.v.values()} == {"p1"}
    r.pass_(7.0)
    assert {v.page for v in r.v.values()} == {"p2"} and "SECOND" in r.text("d1")[1]
    r.reg.remove(r.v["d1"])
    r.pass_(11.0)  # the lead is away: the other member goes on with the wall's pages and the lead's time
    assert r.v["d2"].page == "p1"
    r.join("d1")
    assert r.v["d1"].page == "p1"


def test_rotate_command_switches_the_whole_wall_and_a_fixed_page_does_not_rotate():
    r = KeyRig(rot_cfg(), ["d1", "d2"])
    ctl = StoreController(r.store, r.reg)
    ctl.wall_command(r.config.walls["w"], "rotate", False)
    r.pass_(30.0)
    assert {v.page for v in r.v.values()} == {"p1"} and not any(v.rotating for v in r.v.values())
    r = KeyRig(rot_cfg(page="p2"), ["d1", "d2"])
    r.pass_(30.0)
    assert {v.page for v in r.v.values()} == {"p2"}
    with pytest.raises(ValueError, match="fixed page"):
        StoreController(r.store, r.reg).wall_command(r.config.walls["w"], "rotate", True)
    r.key("d2", "right")
    assert {v.page for v in r.v.values()} == {"p2"} and r.v["d1"].keys.message == "the wall shows a fixed page"


def test_a_key_on_any_member_acts_on_the_whole_wall():
    r = KeyRig(rot_cfg(), ["d1", "d2"])
    assert r.v["d2"].keys is r.v["d1"].keys  # the lead's keyboard setting, one state
    assert r.sent["d2"][-1 if "keys" in r.sent["d2"][-1] else 0]["keys"]["send"]  # asked for keys although its own is off
    r.key("d2", "right")
    assert {v.page for v in r.v.values()} == {"p2"} and "SECOND" in r.text("d1")[1]
    assert r.store.display_state("d1")["page"] == r.store.display_state("d2")["page"] == "p2"
    r.key("d2", "?")  # the help overlay is drawn once, across both screens
    both = [a + b for a, b in zip(r.text("d1"), r.text("d2"))]
    assert any("HELP" in row for row in both)
    r.key("d1", "esc")
    r.key("d2", "b")
    assert not r.v["d1"].screen_on and not r.v["d2"].screen_on
    r.key("d1", "enter")
    assert r.v["d1"].screen_on and r.v["d2"].screen_on


# ---- graphics across a wall ----------------------------------------------------------------------------------------

def gfx_cfg(second="graphics", bezel=None):
    return build_config({
        "pages": {"studio": {"boxes": [], "graphics": {"scene": "clock"}}},
        "displays": {"d1": {"mode": "graphics"}, "d2": {"mode": second}},
        "walls": {"w": {"grid": [["d1", "d2"]], **({"bezel": {"cols": bezel}} if bezel else {})}},
    })


class GfxRig(Rig):
    def __init__(self, config, rotate=0, fmt2="rgb565"):
        self.sessions, self.pumps = {}, {}
        self.rotate, self.fmt2 = rotate, fmt2
        super().__init__(config, ["d1", "d2"], size=(40, 12))

    def join(self, i, size=(40, 12)):
        from tests.transport.test_camera_pages import Session
        from ttywall.transport.gfxpump import GfxPump

        s = self.sessions[i] = Session(320, 192, fmt=self.fmt2 if i == "d2" else "rgb565")
        if i == "d2" and self.rotate:
            s.gfx.update(w=192, h=320, rotate=self.rotate)
        self.out[i] = []
        v = self.v[i] = Viewer(i, size[0], size[1], XTERM, "", self.out[i].append, lambda o: None)
        v.gfx = s.gfx

        def start(make, fps=15.0, max_kbs=0.0, scale=1, tolerance=8):
            p = self.pumps[i] = GfxPump(s, make, fps=fps, scale=scale, max_kbs=max_kbs, tolerance=tolerance,
                                        wall=lambda: self.clock.now if hasattr(self.clock, "now") else self.clock())
            p._task = asyncio.get_running_loop().create_future()  # ticked by the test, "running" to the registry
            return p

        v.gfx_start = start
        v.gfx_stop = lambda: s.frames.append(("g", b""))
        self.reg.add(v)


async def test_one_scene_at_the_combined_size_and_each_member_its_slice():
    r = GfxRig(gfx_cfg(bezel=2))
    a, b = r.pumps["d1"], r.pumps["d2"]
    shared = a.scene._shared
    assert b.scene._shared is shared and a.lock is b.lock
    assert shared.scene.size == (320 * 2 + 2 * 8, 192)  # a bezel of 2 cells of 8 pixels
    assert await a.tick() and await b.tick()
    assert shared.renders == 1 and r.sessions["d1"].kinds() == "GP" and r.sessions["d2"].kinds() == "GP"
    assert a._last_img.size == b._last_img.size == (320, 192)
    assert a._last_img.tobytes() == shared.image.crop((0, 0, 320, 192)).tobytes()
    assert b._last_img.tobytes() == shared.image.crop((336, 0, 656, 192)).tobytes()
    assert r.out["d1"] == [b"A"]  # no text was painted
    r.pass_()
    assert r.pumps["d1"] is a  # nothing changed: the pumps stay


async def test_a_turned_console_gets_the_upright_part():
    r = GfxRig(gfx_cfg(), rotate=1)
    a, b = r.pumps["d1"], r.pumps["d2"]
    assert a.scene._shared.scene.size == (640, 192)
    assert b.scene_size == (320, 192) and await b.tick()
    assert b.size == (192, 320) and b._last_img.size == (320, 192)  # its own pump turns it for the console


@pytest.mark.parametrize("kw", [{"second": "text"}, {"fmt2": "xrgb8888"}])
async def test_a_member_without_the_same_graphics_keeps_the_whole_wall_in_text(kw):
    r = GfxRig(gfx_cfg(kw.get("second", "graphics")), fmt2=kw.get("fmt2", "rgb565"))
    assert not r.pumps and r.v["d1"].last_grid is not None and r.v["d2"].last_grid is not None


async def test_the_wall_leaves_graphics_text_first_and_identify_takes_one_member_out():
    r = GfxRig(gfx_cfg())
    assert r.reg.command_identify("d2")
    r.pass_()
    assert r.v["d2"].gfx_pump is None and r.v["d1"].gfx_pump.running and r.v["d2"].last_grid is not None
    r.pass_(6.0)
    assert r.v["d2"].gfx_pump is r.pumps["d2"] and r.v["d2"].last_grid is None
    r.reg.remove(r.v["d2"])
    r.pass_()
    assert (r.pumps["d1"].scene._shared.scene.size, r.v["d1"].gfx_pump) == ((640, 192), r.pumps["d1"])
    r.join("d2")
    r.v["d2"].gfx = None  # it comes back without a framebuffer
    r.sessions["d1"].frames.clear()
    r.pass_()
    assert r.v["d1"].gfx_pump is None and r.v["d1"].last_grid is not None and r.sessions["d1"].kinds() == "g"


async def test_radar_keys_on_a_member_move_the_one_picture_of_the_wall():
    c = build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"radar": {"boxes": [], "graphics": {"scene": "radar", "source": "sky"}}},
        "displays": {"d1": {"mode": "graphics", "keyboard": {"mode": "navigate"}}, "d2": {"mode": "graphics"}},
        "walls": {"w": {"grid": [["d1", "d2"]]}},
    })

    class R(GfxRig):
        def join(self, i, size=(40, 12)):
            if "sky" not in self.store.source_ids():
                self.store.register_source("sky", 2.0)
                self.store.publish("sky", Snapshot(items=[], facts={"units": "aviation", "tracks": [], "names": [],
                                                                    "trails": []}))
            super().join(i, size)
            self.reg.remove(self.v[i])
            self.v[i].caps = ("keys",)
            self.reg.add(self.v[i])

    r = R(c)
    r.pass_()
    scene = r.pumps["d1"].scene._shared.scene
    assert r.reg.keyboard.on_key(r.v["d2"], "+") == "accepted"
    r.pass_()
    r.pumps["d2"].with_scene(lambda sc: None)
    assert r.v["d1"].keys.gfx.range_km is not None and scene.view_range


# ---- review: what the parts of a wall must not do to each other ------------------------------------------------------

async def test_a_wall_switched_off_and_on_again_starts_new_pictures():
    r = GfxRig(gfx_cfg())
    off = build_config({"pages": {"studio": {"boxes": [], "graphics": {"scene": "clock"}}},
                        "displays": {"d1": {"mode": "graphics"}, "d2": {"mode": "graphics"}},
                        "walls": {"w": {"grid": [["d1", "d2"]], "enabled": False}}})
    r.reg.reconfigure(off)
    r.pass_()
    assert r.pumps["d1"].scene.size == (320, 192)  # each its own picture
    r.reg.reconfigure(gfx_cfg())
    r.pass_()
    assert r.pumps["d2"].scene._shared.scene.size == (640, 192) and r.v["d2"].gfx_pump is r.pumps["d2"]


async def test_a_wall_too_large_for_pictures_shows_text(monkeypatch):
    from ttywall.transport import wallgfx

    monkeypatch.setattr(wallgfx, "MAX_PIXELS", 640 * 192 - 1)
    r = GfxRig(gfx_cfg())
    assert not r.pumps and r.v["d1"].last_grid is not None


def test_pumps_that_disagree_get_the_cheaper_choice():
    from ttywall.transport.wallgfx import SharedScene, SliceScene

    class Scene:
        cheap_fade, max_fps, motion = False, 0, 1.0

        def set_motion_scale(self, x):
            self.motion = x

    sc = Scene()
    shared = SharedScene(sc, lambda: 5.0)
    a, b = SliceScene(shared, (0, 0, 1, 1)), SliceScene(shared, (1, 0, 2, 1))
    a.cheap_fade, b.cheap_fade = True, False
    assert sc.cheap_fade and a.cheap_fade and not b.cheap_fade
    a.set_motion_scale(0.0), b.set_motion_scale(1.0)
    b.max_fps = 15.0
    assert (sc.motion, sc.max_fps) == (0.0, 5.0)
    a.cheap_fade = False
    a.set_motion_scale(1.0)
    assert not sc.cheap_fade and sc.motion == 1.0
    assert not hasattr(SliceScene(SharedScene(object(), lambda: 5.0), (0, 0, 1, 1)), "set_motion_scale")


def test_displays_that_leave_a_wall_no_longer_share_the_keyboard_state():
    r = KeyRig(rot_cfg(), ["d1", "d2"])
    assert r.v["d1"].keys is r.v["d2"].keys
    kb = {"keyboard": {"mode": "navigate"}}
    r.reg.reconfigure(build_config({**BASE, "displays": {"d1": kb, "d2": kb}}))
    a, b = r.v["d1"].keys, r.v["d2"].keys
    assert a is not b and a.sel is not b.sel and a.cam is not b.cam and a.counts is not b.counts


def test_an_override_on_a_member_leaves_the_walls_rotation_alone():
    r = KeyRig(rot_cfg(), ["d1", "d2"])
    ctl = StoreController(r.store, r.reg)
    r.pass_(6.0)
    ctl.set_theme("d2", "dark16")
    r.pass_(5.0)
    assert {v.page for v in r.v.values()} == {"p2"}
    ctl.wall_command(r.config.walls["w"], "rotate", False)
    ctl.set_theme("d1", "dark16")
    assert not any(v.rotating for v in r.v.values())


def test_a_members_pages_are_those_of_the_lead_everywhere():
    from ttywall.control.mqtt import page_options

    c = rot_cfg()
    assert c.page_names_for("d2") == c.page_names_for("d1") == ["p1", "p2"]
    assert page_options(rot_cfg(page="p2"), "d2") == ["p1", "p2"]


@pytest.mark.parametrize("scene", [{"scene": "weather", "source": "wx"}, {"scene": "transit", "source": "bus"},
                                   {"scene": "cameras", "cameras": ["cams/porch", "cams/gate"]}])
async def test_every_kind_of_graphics_page_spans_the_wall(scene):
    from tests.transport.test_camera_pages import FakeHub

    c = build_config({
        "plugins": [{"id": "cams", "type": "selftest"}, {"id": "wx", "type": "selftest"}, {"id": "bus", "type": "selftest"}],
        "pages": {"p": {"boxes": [], "graphics": scene}},
        "displays": {"d1": {"mode": "graphics"}, "d2": {"mode": "graphics"}}, "walls": {"w": {"grid": [["d1", "d2"]]}}})

    class R(GfxRig):
        def join(self, i, size=(40, 12)):
            self.reg.cameras = self.store.cameras = FakeHub()
            if "cams" not in self.store.source_ids():
                self.store.register_source("cams", 60.0)
            super().join(i, size)

    r = R(c)
    r.pass_()
    assert await r.pumps["d1"].tick() and await r.pumps["d2"].tick()
    assert r.pumps["d2"].scene._shared.image.size[0] >= 640 // r.pumps["d2"].scale
    r.reg.want_mirror(r.v["d2"])
    r.pass_()
    assert r.v["d2"].mirror_grid is not None and r.v["d2"].gfx_pump is r.pumps["d2"]


async def test_a_photo_page_on_a_wall_keeps_its_picture_until_every_screen_is_off():
    from tests.photofakes import FakePhotos, source
    from ttywall.core.photos import PhotoHub

    c = build_config({
        "plugins": [{"id": "album1", "type": "selftest"}],
        "pages": {"p": {"boxes": [], "graphics": {"scene": "photos", "source": "album1"}}},
        "displays": {"d1": {"mode": "graphics"}, "d2": {"mode": "graphics"}}, "walls": {"w": {"grid": [["d1", "d2"]]}}})
    plugin = FakePhotos(range(3))

    class R(GfxRig):
        def join(self, i, size=(40, 12)):
            self.reg.photos = PhotoHub(lambda sid: source(plugin), autorun=False)
            if "album1" not in self.store.source_ids():
                self.store.register_source("album1", 60.0)
            super().join(i, size)
            self.v[i].framed = True

    r = R(c)
    r.pass_()
    first = r.pumps["d1"]
    assert await first.tick() and r.v["d2"].gfx_pump is r.pumps["d2"]
    r.reg.command_screen("d1", False)
    r.pass_()
    assert r.v["d1"].gfx_pump is first
    r.reg.command_screen("d2", False)
    r.pass_()
    assert r.v["d1"].gfx_pump is None and r.v["d2"].gfx_pump is None
    r.reg.command_screen("d1", True)
    r.pass_()
    assert r.v["d1"].gfx_pump is r.pumps["d1"] is not first and await r.pumps["d1"].tick()
